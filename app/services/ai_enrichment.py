"""AI enrichment fallback — Pydantic-validated LLM parser for unstructured deal data."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import get_settings
from app.core.exceptions import EnrichmentError, RetryableHTTPError
from app.core.logging import get_logger
from app.schemas.enrichment import EnrichedDealData, EnrichedLineItem
from app.schemas.hubspot import ContactInfo, DealBundle, LineItem

logger = get_logger(__name__)

SYSTEM_PROMPT = """You are a revenue operations data extractor.
Given a raw HubSpot deal payload (possibly messy / incomplete), extract:
- customer_email (required)
- customer_first_name, customer_last_name
- line_items: list of {sku, quantity, title?, price?}
Return ONLY valid JSON matching that shape. Do not invent SKUs that are clearly absent;
prefer extracting from free-text notes, descriptions, and deal names when structured fields are blank.
"""


def _heuristic_parse(raw: dict[str, Any], bundle: DealBundle) -> EnrichedDealData | None:
    """
    Deterministic fallback parser used when no LLM API key is configured,
    or as a first-pass before calling the LLM.
    """
    email = ""
    first = ""
    last = ""
    if bundle.contact and bundle.contact.email:
        email = str(bundle.contact.email)
        first = bundle.contact.first_name
        last = bundle.contact.last_name

    # Search raw payload for emails
    if not email:
        blob = json.dumps(raw)
        match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", blob)
        if match:
            email = match.group(0).lower()

    items: list[EnrichedLineItem] = []
    for li in bundle.line_items:
        sku = (li.sku or "").strip()
        # Try to salvage SKU from title / description
        if not sku or sku.lower() in {"n/a", "unknown", "null", "none", "-"}:
            text = f"{li.title or ''}"
            sku_match = re.search(r"\b([A-Z]{2,}[-_]?\d{3,}[A-Z0-9_-]*)\b", text, re.IGNORECASE)
            if sku_match:
                sku = sku_match.group(1)
            else:
                continue
        try:
            items.append(
                EnrichedLineItem(
                    sku=sku,
                    quantity=max(1, li.quantity),
                    title=li.title,
                    price=li.price,
                )
            )
        except Exception:  # noqa: BLE001, S112
            continue

    # Also scan deal name for SKU patterns
    if not items and bundle.deal_name:
        sku_match = re.search(r"\b([A-Z]{2,}[-_]?\d{3,}[A-Z0-9_-]*)\b", bundle.deal_name, re.IGNORECASE)
        if sku_match:
            items.append(EnrichedLineItem(sku=sku_match.group(1), quantity=1, title=bundle.deal_name))

    if not email or not items:
        return None

    try:
        return EnrichedDealData(
            customer_email=email,
            customer_first_name=first,
            customer_last_name=last,
            line_items=items,
            confidence=0.55,
            notes="heuristic_parser",
        )
    except Exception:  # noqa: BLE001
        return None


def _retry_after_seconds(response: httpx.Response) -> int | float | None:
    """Parse ``Retry-After`` (seconds form) so Celery can honour it.

    HTTP-date form is not supported; the caller falls back to backoff.
    """
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _raise_for_retryable(response: httpx.Response, provider: str) -> None:
    """Raise ``RetryableHTTPError`` for 429 / 5xx, propagating ``Retry-After``.

    Non-retryable 4xx are left to ``raise_for_status`` (terminal path).
    """
    status = response.status_code
    if status == 429 or status >= 500:
        raise RetryableHTTPError(
            f"{provider} returned HTTP {status}",
            status_code=status,
            retry_after=_retry_after_seconds(response),
        )


async def _call_llm(
    *,
    provider: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    extract_json: Any,
) -> EnrichedDealData:
    """Shared HTTP call + retryable classification for the LLM providers.

    ``extract_json`` turns the parsed response body into the dict that
    ``EnrichedDealData.model_validate`` consumes. Per-provider differences
    (endpoint, auth, request body, response shape) live in the callers.
    """
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, headers=headers, json=payload)

    _raise_for_retryable(response, provider)
    response.raise_for_status()
    data = extract_json(response.json())
    return EnrichedDealData.model_validate(data)


async def _call_openai(raw_payload: dict[str, Any]) -> EnrichedDealData:
    settings = get_settings()
    if not settings.openai_api_key:
        raise EnrichmentError("OPENAI_API_KEY not configured")

    payload = {
        "model": settings.ai_model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(raw_payload, default=str)[:12000]},
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }

    def _extract(body: dict[str, Any]) -> dict[str, Any]:
        return json.loads(body["choices"][0]["message"]["content"])

    return await _call_llm(
        provider="OpenAI",
        url="https://api.openai.com/v1/chat/completions",
        headers=headers,
        payload=payload,
        extract_json=_extract,
    )


async def _call_anthropic(raw_payload: dict[str, Any]) -> EnrichedDealData:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise EnrichmentError("ANTHROPIC_API_KEY not configured")

    payload = {
        "model": settings.anthropic_model,
        "max_tokens": 1024,
        "system": SYSTEM_PROMPT,
        "messages": [
            {"role": "user", "content": json.dumps(raw_payload, default=str)[:12000]}
        ],
    }
    headers = {
        "x-api-key": settings.anthropic_api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }

    def _extract(body: dict[str, Any]) -> dict[str, Any]:
        text = body["content"][0]["text"]
        # Extract the JSON object from the response text.
        start = text.find("{")
        end = text.rfind("}") + 1
        return json.loads(text[start:end])

    return await _call_llm(
        provider="Anthropic",
        url="https://api.anthropic.com/v1/messages",
        headers=headers,
        payload=payload,
        extract_json=_extract,
    )


async def enrich_deal(bundle: DealBundle) -> DealBundle:
    """
    If line items / customer data are unstructured or missing SKUs,
    pass the raw payload through a Pydantic-validated LLM parser and
    merge results back onto the DealBundle.
    """
    settings = get_settings()
    if not settings.ai_enrichment_enabled:
        logger.info("ai_enrichment_disabled", deal_id=bundle.deal_id)
        return bundle

    if not bundle.needs_enrichment():
        logger.info("ai_enrichment_skipped", deal_id=bundle.deal_id, reason="data_complete")
        return bundle

    logger.info("ai_enrichment_start", deal_id=bundle.deal_id)

    enriched: EnrichedDealData | None = _heuristic_parse(bundle.raw_payload, bundle)

    if enriched is None or enriched.confidence < 0.7:
        try:
            if settings.openai_api_key:
                enriched = await _call_openai(bundle.raw_payload or bundle.model_dump())
            elif settings.anthropic_api_key:
                enriched = await _call_anthropic(bundle.raw_payload or bundle.model_dump())
            elif enriched is None:
                raise EnrichmentError(
                    "Unable to enrich deal: missing SKUs/email and no LLM API key configured"
                )
        except (EnrichmentError, RetryableHTTPError):
            raise
        except Exception as exc:
            if enriched is None:
                raise EnrichmentError(f"LLM enrichment failed: {exc}") from exc
            logger.warning("ai_enrichment_llm_failed_using_heuristic", error=str(exc))

    assert enriched is not None

    # Merge into bundle
    if not bundle.contact or not bundle.contact.email:
        bundle.contact = ContactInfo(
            email=enriched.customer_email,
            first_name=enriched.customer_first_name,
            last_name=enriched.customer_last_name,
            phone=bundle.contact.phone if bundle.contact else "",
            contact_id=bundle.contact.contact_id if bundle.contact else None,
        )
    elif not bundle.contact.first_name and enriched.customer_first_name:
        bundle.contact.first_name = enriched.customer_first_name
        bundle.contact.last_name = enriched.customer_last_name or bundle.contact.last_name

    # Rebuild line items from enriched data when original SKUs were bad
    merged_items: list[LineItem] = []
    for idx, eli in enumerate(enriched.line_items):
        original = bundle.line_items[idx] if idx < len(bundle.line_items) else None
        merged_items.append(
            LineItem(
                sku=eli.sku,
                quantity=eli.quantity,
                title=eli.title or (original.title if original else None),
                price=eli.price if eli.price is not None else (original.price if original else None),
                discount_percentage=original.discount_percentage if original else 0.0,
                hubspot_line_item_id=original.hubspot_line_item_id if original else None,
            )
        )
    if merged_items:
        bundle.line_items = merged_items

    logger.info(
        "ai_enrichment_complete",
        deal_id=bundle.deal_id,
        confidence=enriched.confidence,
        line_item_count=len(bundle.line_items),
        customer_email=str(bundle.contact.email) if bundle.contact else None,
    )
    return bundle
