"""Durable per-deal workflow state machine.

Why
---
The critical production invariant is:

    One HubSpot deal-close event MUST result in at most one Shopify Draft Order.

Redis ingress dedupe alone does not protect against a worker that creates the
draft order, crashes before recording success, then retries and creates a
second one. This module tracks the workflow lifecycle in Redis and, combined
with provider-side reconciliation (see ``shopify_service.find_draft_order_by_deal``),
gives the worker durable evidence of where a deal is in its lifecycle.

State transitions
-----------------
    RECEIVED ──▶ CLAIMED ──▶ VALIDATED ──▶ DRAFT_ORDER_CREATING
        DRAFT_ORDER_CREATED(shopify_draft_order_id) ──▶ COMPLETED
        any state ──▶ FAILED(last_error)             (terminal, no retry)

Redis is a coordination + short-lived-state store, not the system of record
for the commerce side effect — the Shopify draft order itself (tagged with
``hubspot-deal:{deal_id}``) is the durable evidence. For higher durability the
state can be migrated to PostgreSQL behind the same interface.
"""

from __future__ import annotations

import json
import time
from enum import Enum

import redis

from app.config import get_settings
from app.core.idempotency import get_redis_client
from app.core.logging import get_logger

logger = get_logger(__name__)

WORKFLOW_KEY_PREFIX = "workflow:hubspot:"


class WorkflowStatus(str, Enum):
    RECEIVED = "RECEIVED"  # webhook ingress deduped (first sight)
    CLAIMED = "CLAIMED"  # worker picked the job up
    VALIDATED = "VALIDATED"  # customer resolved + catalog validated
    DRAFT_ORDER_CREATING = "DRAFT_ORDER_CREATING"  # Shopify call in flight
    DRAFT_ORDER_CREATED = "DRAFT_ORDER_CREATED"  # draft order id persisted
    COMPLETED = "COMPLETED"  # success webhook sent
    FAILED = "FAILED"  # terminal failure — no further retries


def workflow_key(deal_id: str) -> str:
    return f"{WORKFLOW_KEY_PREFIX}{deal_id}"


def _ttl() -> int:
    return get_settings().workflow_ttl_seconds


def _encode(value: object) -> str:
    return json.dumps(value, default=str)


def _decode(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


_CLAIM_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local trace_id = ARGV[2]
local ttl = tonumber(ARGV[3])
local stale_seconds = tonumber(ARGV[4])
local claimed_status = ARGV[5]
local completed_status = ARGV[6]
local failed_status = ARGV[7]

local existing_claimed_at = redis.call('HGET', key, 'claimed_at')
if not existing_claimed_at then
    redis.call('HSET', key, 'claimed_at', now, 'status', claimed_status, 'updated_at', now, 'trace_id', trace_id)
    redis.call('EXPIRE', key, ttl)
    return 'claimed'
end

local status = redis.call('HGET', key, 'status')
if status == completed_status then
    return 'completed'
end

if status == failed_status then
    redis.call('HSET', key, 'claimed_at', now, 'status', claimed_status, 'updated_at', now, 'trace_id', trace_id)
    redis.call('EXPIRE', key, ttl)
    return 'reclaimed_failed'
end

local existing_trace = redis.call('HGET', key, 'trace_id')
if trace_id ~= '' and existing_trace == trace_id then
    redis.call('HSET', key, 'claimed_at', now, 'status', claimed_status, 'updated_at', now)
    redis.call('EXPIRE', key, ttl)
    return 'reclaimed_same_trace'
end

if (now - tonumber(existing_claimed_at)) >= stale_seconds then
    redis.call('HSET', key, 'claimed_at', now, 'status', claimed_status, 'updated_at', now, 'trace_id', trace_id)
    redis.call('EXPIRE', key, ttl)
    return 'reclaimed_stale'
end

return 'in_flight'
"""


def claim(deal_id: str, trace_id: str | None = None) -> bool:
    """Atomically claim the workflow for a deal via a single Redis Lua script.

    Returns True when this worker is the first to claim it, when reclaiming
    after a terminal FAILED state, when retrying with the same ``trace_id``,
    or when an existing in-flight claim has exceeded ``claim_stale_seconds``
    (dead worker crash). Returns False when completed or actively in-flight
    on another worker.
    """
    settings = get_settings()
    r = get_redis_client()
    key = workflow_key(deal_id)
    now = time.time()
    outcome = r.eval(
        _CLAIM_LUA,
        1,
        key,
        str(now),
        trace_id or "",
        str(_ttl()),
        str(settings.claim_stale_seconds),
        WorkflowStatus.CLAIMED.value,
        WorkflowStatus.COMPLETED.value,
        WorkflowStatus.FAILED.value,
    )
    if isinstance(outcome, bytes):
        outcome = outcome.decode("utf-8")

    if outcome in {"claimed", "reclaimed_failed", "reclaimed_same_trace", "reclaimed_stale"}:
        logger.info(f"workflow_{outcome}", deal_id=deal_id, key=key, trace_id=trace_id)
        return True

    logger.info(
        "workflow_already_completed" if outcome == "completed" else "workflow_in_flight",
        deal_id=deal_id,
        key=key,
        outcome=outcome,
    )
    return False


def get_workflow(deal_id: str) -> dict | None:
    r = get_redis_client()
    try:
        raw = r.hgetall(workflow_key(deal_id))
    except redis.RedisError:
        return None
    if not raw:
        return None
    return {k: value for k, value in raw.items()}


def set_status(deal_id: str, status: WorkflowStatus, **fields) -> None:
    r = get_redis_client()
    key = workflow_key(deal_id)
    mapping = {"status": status.value, "updated_at": time.time()}
    mapping.update({k: v for k, v in fields.items() if v is not None})
    r.hset(key, mapping=mapping)
    r.expire(key, _ttl())


def record_draft_order(
    deal_id: str,
    *,
    shopify_draft_order_id: str,
    total_amount: str | None = None,
    customer_id: str | None = None,
) -> None:
    """Persist the Shopify draft order id immediately after creation."""
    set_status(
        deal_id,
        WorkflowStatus.DRAFT_ORDER_CREATED,
        shopify_draft_order_id=shopify_draft_order_id,
        total_amount=total_amount,
        customer_id=customer_id,
    )
    logger.info(
        "workflow_draft_order_recorded",
        deal_id=deal_id,
        shopify_draft_order_id=shopify_draft_order_id,
    )


def get_draft_order_id(deal_id: str) -> str | None:
    workflow = get_workflow(deal_id)
    if not workflow:
        return None
    draft_id = workflow.get("shopify_draft_order_id")
    return str(draft_id) if draft_id else None


def mark_failed(deal_id: str, error: str, attempts: int) -> None:
    set_status(deal_id, WorkflowStatus.FAILED, last_error=error[:2000], attempts=attempts)


def is_completed(deal_id: str) -> bool:
    workflow = get_workflow(deal_id)
    return bool(workflow and workflow.get("status") == WorkflowStatus.COMPLETED.value)


def completion_payload(deal_id: str) -> dict | None:
    """Return the recorded success payload for an already-completed deal."""
    workflow = get_workflow(deal_id)
    if not workflow or workflow.get("status") != WorkflowStatus.COMPLETED.value:
        return None
    draft_id = workflow.get("shopify_draft_order_id") or ""
    return {
        "deal_id": deal_id,
        "status": WorkflowStatus.COMPLETED.value,
        "shopify_draft_order_id": draft_id,
        "total_amount": workflow.get("total_amount"),
        "customer_id": workflow.get("customer_id"),
        "line_item_count": int(workflow.get("line_item_count") or 0),
    }


def mark_completed(deal_id: str, **result) -> None:
    set_status(deal_id, WorkflowStatus.COMPLETED, **result)


def initialize(deal_id: str) -> None:
    """Record ingress (RECEIVED) for a first-sight event.

    Best-effort: the webhook must still accept the event if the workflow
    state layer momentarily fails.

    If the previous run ended in FAILED, reset to RECEIVED so a webhook
    redrive after fixing the root cause starts from a clean state.
    """
    try:
        r = get_redis_client()
        key = workflow_key(deal_id)
        now = time.time()
        if r.hsetnx(key, "status", WorkflowStatus.RECEIVED.value):
            r.hset(key, mapping={"received_at": now, "updated_at": now})
            r.expire(key, _ttl())
        else:
            current = get_workflow(deal_id)
            if current and current.get("status") == WorkflowStatus.FAILED.value:
                r.hset(key, mapping={"status": WorkflowStatus.RECEIVED.value, "received_at": now, "updated_at": now})
                r.expire(key, _ttl())
                logger.info("workflow_reset_after_failure", deal_id=deal_id, key=key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("workflow_initialize_failed", deal_id=deal_id, error=str(exc))