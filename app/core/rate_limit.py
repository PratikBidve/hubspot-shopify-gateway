"""Sliding-window IP rate limiter backed by Redis."""

from __future__ import annotations

import time
import uuid

from app.config import get_settings
from app.core.idempotency import get_redis_client
from app.core.logging import get_logger

logger = get_logger(__name__)

# Kept for test imports
RATE_LIMIT_REQUESTS = 30
RATE_LIMIT_WINDOW = 60

_RATE_LIMIT_LUA = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, ARGV[1])
local count = redis.call('ZCARD', KEYS[1])
if count >= tonumber(ARGV[2]) then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
    return 1
end
redis.call('ZADD', KEYS[1], ARGV[4], ARGV[5])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return 0
"""


def is_rate_limited(client_ip: str) -> bool:
    """
    Returns True if ``client_ip`` has exceeded the configured rate limit.
    """
    settings = get_settings()
    limit = settings.rate_limit_requests
    window = settings.rate_limit_window_seconds

    r = get_redis_client()
    key = f"rate_limit:{client_ip}"
    now = time.time()
    window_start = now - window
    member = f"{now}:{uuid.uuid4().hex[:8]}"

    exceeded = r.eval(
        _RATE_LIMIT_LUA,
        1,
        key,
        str(window_start),
        str(limit),
        str(window),
        str(now),
        member,
    )
    if int(exceeded) == 1:
        logger.warning(
            "rate_limit_exceeded",
            client_ip=client_ip,
            limit=limit,
        )
        return True
    return False
