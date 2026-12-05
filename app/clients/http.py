"""Shared async HTTP helpers with retry/error mapping.

Classification
--------------------
* Transport failures (timeouts, DNS, connection errors) and HTTP 408 / 429 /
  5xx raise :class:`RetryableHTTPError` — Celery retries these with backoff.
* HTTP 4xx are non-retryable. ``raise_for_status`` raises
  ``httpx.HTTPStatusError``, which the service layers convert into their
  domain ``*APIError`` (terminal). A bad token, invalid payload or missing
  user must never burn five retries.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.exceptions import RetryableHTTPError
from app.core.logging import get_logger

logger = get_logger(__name__)

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# Status codes indicating a transient server-side condition worth retrying.
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})

# Transport-level signals that are inherently transient.
TRANSIENT_EXCEPTIONS = (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError)


def _parse_retry_after(response: httpx.Response) -> int | float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        # HTTP-date form is not supported; the caller falls back to backoff.
        return None


def raise_for_retryable(response: httpx.Response, service: str) -> None:
    """Raise RetryableHTTPError for 408 / 429 / 5xx responses.

    Non-retryable 4xx responses are intentionally left to ``raise_for_status``
    so they surface as terminal (non-retried) errors.
    """
    status = response.status_code
    if status in RETRYABLE_STATUS_CODES:
        retry_after = _parse_retry_after(response)
        logger.warning(
            "retryable_http_error",
            service=service,
            status_code=status,
            retry_after=retry_after,
            body=response.text[:500],
        )
        raise RetryableHTTPError(
            f"{service} returned HTTP {status}",
            status_code=status,
            retry_after=retry_after,
            response=response,
        )


async def request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json: Any = None,
    data: Any = None,
    params: dict[str, Any] | None = None,
    service: str = "http",
    timeout: httpx.Timeout | None = None,
) -> dict[str, Any]:
    """Execute an HTTP request and return parsed JSON.

    Raises ``RetryableHTTPError`` for transient conditions and
    ``httpx.HTTPStatusError`` for terminal (4xx) status codes.
    """
    async with httpx.AsyncClient(timeout=timeout or DEFAULT_TIMEOUT) as client:
        try:
            response = await client.request(
                method,
                url,
                headers=headers,
                json=json,
                data=data,
                params=params,
            )
        except TRANSIENT_EXCEPTIONS as exc:
            raise RetryableHTTPError(
                f"{service} request failed: {type(exc).__name__}: {exc}",
                status_code=None,
            ) from exc

        # 408 / 429 / 5xx -> retryable; remaining 4xx -> terminal.
        raise_for_retryable(response, service)
        response.raise_for_status()
        if not response.content:
            return {}
        return response.json()