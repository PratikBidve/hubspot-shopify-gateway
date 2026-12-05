"""HTTP error taxonomy — retryable vs terminal classification."""

from __future__ import annotations

import httpx
import pytest

from app.clients.http import raise_for_retryable, request_json
from app.core.exceptions import RetryableHTTPError


def _response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        headers=headers or {},
        text="",
        request=httpx.Request("POST", "http://ignored"),
    )


def test_429_raises_retryable():
    with pytest.raises(RetryableHTTPError) as exc_info:
        raise_for_retryable(_response(429), "shopify")
    assert exc_info.value.status_code == 429


def test_429_captures_retry_after():
    with pytest.raises(RetryableHTTPError) as exc_info:
        raise_for_retryable(_response(429, {"Retry-After": "90"}), "shopify")
    assert exc_info.value.retry_after == 90


def test_5xx_raises_retryable():
    for status in (500, 502, 503, 504):
        with pytest.raises(RetryableHTTPError):
            raise_for_retryable(_response(status), "hubspot")


def test_408_is_retryable():
    with pytest.raises(RetryableHTTPError):
        raise_for_retryable(_response(408), "airtable")


def test_4xx_is_terminal_path():
    # 4xx must NOT be classified retryable — they surface via raise_for_status
    # (the service layer maps them to terminal *APIError).
    for status in (400, 401, 403, 404, 409, 422):
        raise_for_retryable(_response(status), "shopify")  # must not raise


class _FakeAsyncClient:
    """Replaces httpx.AsyncClient so request_json exercises our mapping."""

    def __init__(self, outcome):
        self.outcome = outcome

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, *args, **kwargs):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.mark.asyncio
async def test_timeout_maps_to_retryable(monkeypatch):
    monkeypatch.setattr(
        "app.clients.http.httpx.AsyncClient",
        lambda **kw: _FakeAsyncClient(
            httpx.ConnectTimeout("boom", request=httpx.Request("GET", "http://x"))
        ),
    )
    with pytest.raises(RetryableHTTPError) as exc_info:
        await request_json("GET", "http://x", service="shopify")
    assert exc_info.value.status_code is None


@pytest.mark.asyncio
async def test_500_maps_to_retryable(monkeypatch):
    resp = _response(503)
    monkeypatch.setattr(
        "app.clients.http.httpx.AsyncClient",
        lambda **kw: _FakeAsyncClient(resp),
    )
    with pytest.raises(RetryableHTTPError):
        await request_json("GET", "http://x", service="hubspot")


@pytest.mark.asyncio
async def test_400_maps_to_terminal_http_errors(monkeypatch):
    resp = _response(400)
    monkeypatch.setattr(
        "app.clients.http.httpx.AsyncClient",
        lambda **kw: _FakeAsyncClient(resp),
    )
    with pytest.raises(httpx.HTTPStatusError):
        await request_json("GET", "http://x", service="shopify")