"""Dead-letter queue for terminal (non-retryable) pipeline failures.

Terminal failures (bad credentials, invalid payloads, missing catalog
mappings, Shopify user errors) are NOT retried — burning retry budget on a
400 is pointless. Instead the event is persisted to ``dlq:hubspot`` so a
human (or an external reconciliation job) can review and replay it after
correcting the root cause.

Replay: ``python -m app.core.dead_letter --replay`` re-enqueues all queued
events as fresh Celery tasks.
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.core.idempotency import get_redis_client
from app.core.logging import get_logger

logger = get_logger(__name__)

DLQ_KEY = "dlq:hubspot"
MAX_RECORDS_PER_ENTRY = 500


def enqueue_terminal_failure(deal_id: str, error: str, *, error_type: str = "TerminalError") -> None:
    """Persist a terminal failure for manual review / replay."""
    entry = {
        "deal_id": deal_id,
        "error": str(error)[:2000],
        "error_type": error_type,
        "occurred_at": time.time(),
        "attempts": 0,
    }
    try:
        r = get_redis_client()
        r.lpush(DLQ_KEY, json.dumps(entry))
        r.ltrim(DLQ_KEY, 0, MAX_RECORDS_PER_ENTRY - 1)
        logger.error("dead_letter_enqueued", deal_id=deal_id, error_type=error_type, key=DLQ_KEY)
    except Exception as exc:  # never let DLQ failure mask the real error
        logger.exception("dead_letter_enqueue_failed", deal_id=deal_id, error=str(exc))


def list_entries(limit: int = 50) -> list[dict[str, Any]]:
    r = get_redis_client()
    raw = r.lrange(DLQ_KEY, 0, limit - 1)
    entries: list[dict[str, Any]] = []
    for item in raw:
        try:
            entries.append(json.loads(item))
        except (TypeError, ValueError):
            continue
    return entries


def drain(limit: int = 100) -> list[dict[str, Any]]:
    """Atomically pop up to ``limit`` entries from the DLQ in FIFO order."""
    r = get_redis_client()
    entries: list[dict[str, Any]] = []
    for _ in range(limit):
        item = r.rpop(DLQ_KEY)
        if item is None:
            break
        try:
            entries.append(json.loads(item))
        except (TypeError, ValueError):
            continue
    return entries


if __name__ == "__main__":
    import argparse
    import asyncio
    import sys

    from app.workers.tasks import process_hubspot_deal

    parser = argparse.ArgumentParser(description="Inspect / replay the dead-letter queue")
    parser.add_argument("--replay", action="store_true", help="Re-enqueue all DLQ entries as Celery tasks")
    parser.add_argument("--list", action="store_true", help="List DLQ entries")
    args = parser.parse_args()

    if args.list:
        for entry in list_entries():
            print(json.dumps(entry, indent=2))
        sys.exit(0)

    if args.replay:
        entries = drain()
        if not entries:
            print("DLQ is empty")
            sys.exit(0)
        for entry in entries:
            process_hubspot_deal.delay(entry["deal_id"], f"dlq-replay:{entry['occurred_at']}")
            print(f"re-enqueued deal {entry['deal_id']}")
        sys.exit(0)

    parser.print_help()
    sys.exit(1)