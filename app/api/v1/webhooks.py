"""HubSpot deal-close webhook ingestion."""

from __future__ import annotations

import json
import time
import uuid

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.core import workflow
from app.core.idempotency import clear_idempotency_key, is_duplicate
from app.core.logging import get_logger
from app.core.net import get_client_ip
from app.core.rate_limit import is_rate_limited
from app.core.security import verify_hubspot_signature
from app.workers.tasks import process_hubspot_deal

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
logger = get_logger(__name__)


def _extract_single_deal_id(item: dict) -> str | None:
    for key in ("deal_id", "dealId", "dealID", "objectId", "object_id"):
        if item.get(key) is not None:
            return str(item[key])
    data = item.get("data") or item.get("properties") or {}
    if isinstance(data, dict):
        for key in ("deal_id", "dealId", "dealID", "objectId", "object_id"):
            if data.get(key) is not None:
                return str(data[key])
    return None


def _extract_deal_events(payload: dict | list) -> list[dict[str, str | None]]:
    """Extract up to 100 deal events from single or batch HubSpot webhook payloads."""
    raw_items: list[dict] = []
    if isinstance(payload, list):
        raw_items = [item for item in payload[:100] if isinstance(item, dict)]
    elif isinstance(payload, dict):
        raw_items = [payload]

    events: list[dict[str, str | None]] = []
    for item in raw_items:
        deal_id = _extract_single_deal_id(item)
        if not deal_id:
            continue
        prop_name = item.get("propertyName") or item.get("property_name")
        prop_value = item.get("propertyValue") or item.get("property_value")
        events.append(
            {
                "deal_id": deal_id,
                "property_name": str(prop_name) if prop_name is not None else None,
                "property_value": str(prop_value) if prop_value is not None else None,
            }
        )
    return events


def _canonical_request_uri(request: Request) -> str:
    """Reconstruct the URI exactly as HubSpot signed it.

    Behind a TLS-terminating proxy the internal ``request.url`` would be
    ``http://<pod>:8000/...`` while HubSpot signed ``https://<public-host>/...``.
    When ``trust_proxy_headers`` is enabled we rebuild the URI from the
    forwarded scheme / host so v3 signatures verify correctly.
    """
    from app.config import get_settings

    settings = get_settings()
    query = f"?{request.url.query}" if request.url.query else ""
    if settings.trust_proxy_headers:
        proto = request.headers.get("X-Forwarded-Proto") or request.url.scheme
        host = (
            request.headers.get("X-Forwarded-Host")
            or request.headers.get("Host")
            or request.url.netloc
        )
        return f"{proto}://{host}{request.url.path}{query}"
    return f"{request.url.scheme}://{request.url.netloc}{request.url.path}{query}"


@router.post("/hubspot/deal-close")
async def hubspot_deal_close(
    request: Request,
    x_hubspot_signature: str | None = Header(default=None, alias="X-HubSpot-Signature"),
    x_hubspot_signature_v3: str | None = Header(default=None, alias="X-HubSpot-Signature-V3"),
    x_hubspot_request_timestamp: str | None = Header(
        default=None, alias="X-HubSpot-Request-Timestamp"
    ),
) -> JSONResponse:
    """
    Ingest HubSpot deal-close events.

    - Verifies HMAC signature (401 on failure); v3 requests are checked
      for replay freshness (5-minute timestamp window)
    - Deduplicates via Redis idempotency key (200 on duplicate)
    - Enqueues Celery task and returns 202 within ~50ms
    """
    started = time.perf_counter()
    client_ip = get_client_ip(request)

    if is_rate_limited(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    body = await request.body()

    settings = get_settings()
    if len(body) > settings.max_body_bytes:
        logger.warning(
            "webhook_body_too_large",
            client_ip=client_ip,
            body_bytes=len(body),
            max_bytes=settings.max_body_bytes,
        )
        raise HTTPException(status_code=413, detail="Request body too large")

    signature = x_hubspot_signature_v3 or x_hubspot_signature

    if not verify_hubspot_signature(
        body,
        signature,
        method=request.method,
        request_uri=_canonical_request_uri(request),
        timestamp=x_hubspot_request_timestamp if x_hubspot_signature_v3 else None,
    ):
        logger.warning("webhook_unauthorized", client_ip=client_ip)
        raise HTTPException(status_code=401, detail="Invalid HubSpot signature")

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid JSON body: {exc}") from exc

    events = _extract_deal_events(payload)
    if not events:
        raise HTTPException(status_code=422, detail="deal_id not found in payload")

    target_stage = (settings.hubspot_target_dealstage or "").strip().lower()
    if target_stage:
        events = [
            ev
            for ev in events
            if (ev.get("property_name") or "").lower() == "dealstage"
            and (ev.get("property_value") or "").strip().lower() == target_stage
        ]
        if not events:
            return JSONResponse(
                status_code=200,
                content={
                    "status": "ignored",
                    "reason": "dealstage_filter",
                    "results": [],
                },
            )

    # Dedupe per deal_id within the batch while preserving order.
    unique_deal_ids: list[str] = []
    seen_deals: set[str] = set()
    for ev in events:
        did = ev["deal_id"]
        if did and did not in seen_deals:
            seen_deals.add(did)
            unique_deal_ids.append(did)

    results: list[dict[str, str]] = []
    for deal_id in unique_deal_ids:
        if is_duplicate(deal_id):
            results.append(
                {
                    "status": "duplicate",
                    "deal_id": deal_id,
                    "message": "Event already accepted within TTL window",
                }
            )
            continue

        workflow.initialize(deal_id)
        trace_id = getattr(request.state, "trace_id", None) or str(uuid.uuid4())
        try:
            process_hubspot_deal.delay(deal_id, trace_id)
        except Exception:
            clear_idempotency_key(deal_id)
            raise

        results.append(
            {
                "status": "accepted",
                "deal_id": deal_id,
                "trace_id": trace_id,
            }
        )

    elapsed_ms = (time.perf_counter() - started) * 1000
    accepted_count = sum(1 for r in results if r["status"] == "accepted")
    duplicate_count = len(results) - accepted_count
    logger.info(
        "webhook_batch_processed",
        total=len(results),
        accepted=accepted_count,
        duplicate=duplicate_count,
        elapsed_ms=round(elapsed_ms, 2),
    )

    if len(results) == 1:
        single = results[0]
        code = 202 if single["status"] == "accepted" else 200
        return JSONResponse(status_code=code, content=single)

    status_code = 202 if accepted_count > 0 else 200
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "accepted" if accepted_count > 0 else "duplicate",
            "accepted_count": accepted_count,
            "duplicate_count": duplicate_count,
            "results": results,
        },
    )
