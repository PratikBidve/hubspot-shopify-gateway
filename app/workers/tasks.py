"""Celery background tasks — HubSpot deal-close → Shopify draft order pipeline.

Retry taxonomy
--------------
* ``RetryableHTTPError`` (timeouts, connect errors, 408, 429 w/ Retry-After,
  and most 5xx) → retried with exponential backoff or the server-provided
  Retry-After. On exhaustion the deal is alerted and moved to the DLQ.
* ``TerminalError`` (4xx API errors, catalog/enrichment failures, missing
  business data) → never retried. The outcome is persisted, alerted, placed in
  the dead-letter queue for review, and the ingress idempotency key is cleared
  so it can be re-driven once the root cause is fixed.
* Any other unexpected exception → retried under a transient assumption; on
  exhaustion it is handled like a terminal failure.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from celery.exceptions import MaxRetriesExceededError

from app.core import workflow
from app.core.dead_letter import enqueue_terminal_failure
from app.core.exceptions import (
    CatalogValidationError,
    EnrichmentError,
    RetryableHTTPError,
    TerminalError,
)
from app.core.idempotency import clear_idempotency_key
from app.core.logging import deal_id_var, get_logger, trace_id_var
from app.core.workflow import WorkflowStatus
from app.services import (
    ai_enrichment,
    airtable_service,
    hubspot_service,
    shopify_service,
)
from app.services.alert_service import (
    send_alert_webhook,
    send_error_webhook,
    send_success_webhook,
)
from app.workers.celery_app import celery_app

logger = get_logger(__name__)

MAX_RETRIES = 5
BACKOFF_FACTOR = 2  # exponential: 2^retries seconds


def _run(coro: Any) -> Any:
    """Run an async coroutine from sync Celery worker context."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def retry_countdown(exc: RetryableHTTPError, attempt: int) -> int:
    """Seconds before the next retry — honour Retry-After when provided."""
    if exc.retry_after is not None:
        return int(exc.retry_after)
    return int(BACKOFF_FACTOR ** attempt)


def _fail_permanently(
    deal_id: str,
    trace_id: str,
    error: str,
    error_type: str,
    attempts: int,
) -> None:
    """Terminal handling shared by every permanent-failure path."""
    workflow.mark_failed(deal_id, error, attempts)
    clear_idempotency_key(deal_id)  # allow manual redrive after root-cause fix
    enqueue_terminal_failure(deal_id, error, error_type=error_type)
    _run(send_error_webhook(error, deal_id=deal_id))


@celery_app.task(
    name="app.workers.tasks.process_hubspot_deal",
    bind=True,
    max_retries=MAX_RETRIES,
    acks_late=True,
    autoretry_for=(),  # retries are handled explicitly for backoff control
)
def process_hubspot_deal(self, deal_id: str, trace_id: str | None = None) -> dict[str, Any]:
    """
    Background orchestration:

    1. HubSpot extraction
    2. AI enrichment fallback
    3. Shopify customer deduplication
    4. Airtable catalog / SKU validation
    5. Shopify Draft Order generation (at most one per deal)
    """
    trace_id = trace_id or str(uuid.uuid4())
    trace_token = trace_id_var.set(trace_id)
    deal_token = deal_id_var.set(str(deal_id))
    started = time.perf_counter()

    logger.info("process_hubspot_deal_started", deal_id=deal_id, trace_id=trace_id)

    claimed = workflow.claim(deal_id, trace_id)
    if not claimed:
        if workflow.is_completed(deal_id):
            # A previous run already produced the draft order — redelivery must
            # never create a second one.
            existing = workflow.completion_payload(deal_id) or {"deal_id": deal_id}
            logger.info(
                "process_hubspot_deal_already_completed",
                deal_id=deal_id,
                trace_id=trace_id,
                shopify_draft_order_id=existing.get("shopify_draft_order_id"),
            )
            return existing
        logger.info(
            "process_hubspot_deal_in_flight_skipped",
            deal_id=deal_id,
            trace_id=trace_id,
        )
        return {"deal_id": deal_id, "trace_id": trace_id, "status": "in_flight"}

    try:
        result = _run(_process_deal_async(deal_id, trace_id))
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "process_hubspot_deal_completed",
            deal_id=deal_id,
            trace_id=trace_id,
            shopify_draft_order_id=result.get("shopify_draft_order_id"),
            total_amount=result.get("total_amount"),
            customer_id=result.get("customer_id"),
            duration_ms=duration_ms,
        )
        return result
    except RetryableHTTPError as exc:
        countdown = retry_countdown(exc, self.request.retries)
        logger.warning(
            "process_hubspot_deal_retry",
            deal_id=deal_id,
            trace_id=trace_id,
            attempt=self.request.retries + 1,
            max_retries=MAX_RETRIES,
            countdown=countdown,
            error=str(exc),
            status_code=exc.status_code,
        )
        try:
            raise self.retry(exc=exc, countdown=countdown)
        except MaxRetriesExceededError:
            _fail_permanently(
                deal_id,
                trace_id,
                f"Transient failure retried {MAX_RETRIES} times for deal {deal_id}: {exc}",
                error_type="RetryExhausted",
                attempts=MAX_RETRIES,
            )
            raise
    except TerminalError as exc:
        # Terminal by contract: real credentials, invalid payload, missing
        # catalog mapping or Shopify user error. Never retry — alert + DLQ.
        logger.error(
            "process_hubspot_deal_terminal_failure",
            deal_id=deal_id,
            trace_id=trace_id,
            error=str(exc),
            error_type=type(exc).__name__,
        )
        _fail_permanently(
            deal_id,
            trace_id,
            str(exc),
            error_type=type(exc).__name__,
            attempts=self.request.retries,
        )
        raise
    except Exception as exc:
        # Unknown failure — assume transient and retry, then handle permanently.
        countdown = int(BACKOFF_FACTOR ** self.request.retries)
        logger.exception(
            "process_hubspot_deal_unexpected_error",
            deal_id=deal_id,
            trace_id=trace_id,
            error=str(exc),
        )
        try:
            raise self.retry(exc=exc, countdown=countdown)
        except MaxRetriesExceededError:
            _fail_permanently(
                deal_id,
                trace_id,
                f"Deal {deal_id} failed permanently after {MAX_RETRIES} retries: {exc}",
                error_type="UnexpectedError",
                attempts=MAX_RETRIES,
            )
            raise
    finally:
        trace_id_var.reset(trace_token)
        deal_id_var.reset(deal_token)


async def _process_deal_async(deal_id: str, trace_id: str) -> dict[str, Any]:
    # 0. A prior attempt may already have produced the draft order but crashed
    #    before recording success — reuse it instead of duplicating.
    existing_draft_id = workflow.get_draft_order_id(deal_id)
    if existing_draft_id:
        wf = workflow.get_workflow(deal_id) or {}
        result = {
            "deal_id": deal_id,
            "trace_id": trace_id,
            "shopify_draft_order_id": existing_draft_id,
            "total_amount": wf.get("total_amount"),
            "customer_id": wf.get("customer_id"),
            "line_item_count": int(wf.get("line_item_count") or 0),
            "status": "completed",
        }
        logger.info("draft_order_already_existed_reused", **result)
        await send_success_webhook({"event": "draft_order_created", **result})
        workflow.mark_completed(
            deal_id,
            shopify_draft_order_id=existing_draft_id,
            total_amount=wf.get("total_amount"),
            customer_id=wf.get("customer_id"),
            line_item_count=result["line_item_count"],
        )
        return result

    # 1. HubSpot Extraction
    bundle = await hubspot_service.extract_deal_bundle(deal_id)

    # 2. AI Enrichment Fallback
    bundle = await ai_enrichment.enrich_deal(bundle)

    if not bundle.contact or not bundle.contact.email:
        raise EnrichmentError(f"Deal {deal_id} has no customer email after enrichment")
    if not bundle.line_items:
        raise EnrichmentError(f"Deal {deal_id} has no line items after enrichment")

    email = str(bundle.contact.email)

    # 3. Shopify Customer Deduplication
    customer_id = await shopify_service.resolve_or_create_customer(
        email=email,
        first_name=bundle.contact.first_name,
        last_name=bundle.contact.last_name,
        phone=bundle.contact.phone,
    )

    # 4. Catalog & SKU Validation
    validated_items: list[dict[str, Any]] = []
    has_line_discounts = False
    for item in bundle.line_items:
        try:
            catalog = await airtable_service.validate_sku(
                item.sku,
                requested_qty=item.quantity,
                deal_price=item.price,
            )
        except CatalogValidationError as exc:
            logger.error(
                "catalog_validation_failed",
                deal_id=deal_id,
                sku=item.sku,
                error=str(exc),
            )
            await send_alert_webhook(
                str(exc),
                deal_id=deal_id,
                sku=item.sku,
                extra={"quantity": item.quantity},
            )
            raise

        price = item.price if item.price is not None else catalog.get("catalog_price") or 0.0
        if item.discount_percentage and float(item.discount_percentage) > 0:
            price = float(price) * (1 - float(item.discount_percentage) / 100)
            has_line_discounts = True

        validated_items.append(
            {
                "sku": item.sku,
                "quantity": item.quantity,
                "title": catalog.get("title") or item.title or item.sku,
                "price": f"{float(price):.2f}",
            }
        )

    order_discount = (
        float(bundle.discount_percentage or 0.0) if not has_line_discounts else 0.0
    )

    workflow.set_status(deal_id, WorkflowStatus.VALIDATED)

    # 5. Shopify Draft Order Generation (at most one per deal).
    draft_input = shopify_service.build_draft_order_input(
        deal_id=deal_id,
        customer_id=customer_id,
        email=email,
        note=bundle.deal_name or f"HubSpot Deal {deal_id}",
        line_items=validated_items,
        company_id=bundle.company.company_id if bundle.company else "",
        shipping={
            "address1": bundle.delivery_address,
            "city": bundle.delivery_city,
            "country": bundle.delivery_country,
            "zip": bundle.delivery_zip,
        },
        billing={
            "address1": bundle.billing_address,
            "city": bundle.billing_city,
            "country": bundle.billing_country,
            "zip": bundle.billing_postal_code,
            "company": bundle.company.company_name if bundle.company else None,
        },
        discount_percentage=order_discount,
        currency_code=bundle.currency_code,
    )

    workflow.set_status(deal_id, WorkflowStatus.DRAFT_ORDER_CREATING)
    draft, _reused = await shopify_service.reconcile_or_create_draft_order(deal_id, draft_input)

    workflow.record_draft_order(
        deal_id,
        shopify_draft_order_id=draft.draft_order_id,
        total_amount=draft.total_price,
        customer_id=draft.customer_id or customer_id,
    )

    result = {
        "deal_id": deal_id,
        "trace_id": trace_id,
        "shopify_draft_order_id": draft.draft_order_id,
        "total_amount": draft.total_price,
        "customer_id": draft.customer_id or customer_id,
        "line_item_count": len(validated_items),
        "status": draft.status,
    }

    # Structured success log (also mirrored at the task wrapper).
    logger.info("draft_order_pipeline_success", **result)

    await send_success_webhook({"event": "draft_order_created", **result})
    workflow.mark_completed(
        deal_id,
        shopify_draft_order_id=draft.draft_order_id,
        total_amount=draft.total_price,
        customer_id=draft.customer_id or customer_id,
        line_item_count=len(validated_items),
    )
    return result