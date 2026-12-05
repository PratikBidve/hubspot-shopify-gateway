"""Redis-backed idempotency for HubSpot deal-close events."""

from __future__ import annotations

import redis

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

IDEMPOTENCY_KEY_PREFIX = "idempotency:hubspot:"

# Module-level connection pool shared by every call to ``get_redis_client``.
# Each call previously did ``Redis.from_url`` and thus opened its own pool —
# fine at low volume, a connection leak at burst rate. The pool is created
# lazily on first use and rebuilt when the configured URL changes (so a
# settings reload in tests keeps working). The client object returned per
# call is cheap; only the underlying pool is shared.
_connection_pool: redis.ConnectionPool | None = None
_connection_pool_url: str | None = None


def get_redis_client() -> redis.Redis:
    """Return a Redis client bound to a shared, lazily-created connection pool.

    ``get_redis_client`` stays a plain module-level function so it can still
    be patched by name in tests (``@patch("app.core.idempotency.get_redis_client")``);
    only the underlying pool is reused, which is what the per-call leak was.
    """
    global _connection_pool, _connection_pool_url
    settings = get_settings()
    url = settings.redis_url
    if _connection_pool is None or _connection_pool_url != url:
        _connection_pool = redis.ConnectionPool.from_url(url, decode_responses=True)
        _connection_pool_url = url
    return redis.Redis(connection_pool=_connection_pool)


def idempotency_key(deal_id: str) -> str:
    return f"{IDEMPOTENCY_KEY_PREFIX}{deal_id}"


def is_duplicate(deal_id: str) -> bool:
    """
    Atomically claim processing for ``deal_id``.

    Returns True if this deal was already seen within the TTL window
    (duplicate event). Returns False on first sight (key newly set).
    """
    settings = get_settings()
    r = get_redis_client()
    key = idempotency_key(deal_id)
    was_set = r.set(key, "1", ex=settings.idempotency_ttl_seconds, nx=True)
    if was_set:
        logger.info("idempotency_key_set", deal_id=deal_id, key=key)
        return False
    logger.warning("idempotency_duplicate", deal_id=deal_id, key=key)
    return True


def clear_idempotency_key(deal_id: str) -> None:
    """Clear idempotency key so a failed deal can be retried."""
    r = get_redis_client()
    key = idempotency_key(deal_id)
    r.delete(key)
    logger.info("idempotency_key_cleared", deal_id=deal_id, key=key)


# Backward-compatible alias used by legacy tests / tasks
def clear_processed_deal(deal_id: str) -> None:
    clear_idempotency_key(deal_id)
