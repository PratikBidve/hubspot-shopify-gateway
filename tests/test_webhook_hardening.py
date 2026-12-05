"""Webhook hardening — body limit, proxy-aware v3 URI, payload validation."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from unittest.mock import patch

from app.config import get_settings
from app.core.security import compute_hubspot_v1_signature
from app.main import app


def _sign(body: bytes) -> str:
    return compute_hubspot_v1_signature(body)


@pytest.mark.asyncio
async def test_webhook_rejects_oversized_body():
    get_settings().max_body_bytes = 10
    body = json.dumps({"deal_id": "1001", "padding": "x" * 40}).encode()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
            patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        ):
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={"Content-Type": "application/json", "X-HubSpot-Signature": _sign(body)},
            )
    assert resp.status_code == 413


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_json():
    body = b"{invalid"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
            patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        ):
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={"Content-Type": "application/json", "X-HubSpot-Signature": _sign(body)},
            )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_webhook_rejects_missing_deal_id():
    body = json.dumps({"subscription_type": "deal.propertyChange"}).encode()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
            patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        ):
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={"Content-Type": "application/json", "X-HubSpot-Signature": _sign(body)},
            )
    assert resp.status_code == 422


def test_canonical_uri_uses_forwarded_proto_when_trusted():
    from unittest.mock import AsyncMock, MagicMock

    from app.api.v1.webhooks import _canonical_request_uri

    get_settings().trust_proxy_headers = True
    req = MagicMock()
    req.headers = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "api.acme.com",
        "Host": "internal:8000",
    }
    req.url.scheme = "http"
    req.url.netloc = "10.0.1.5:8000"
    req.url.path = "/api/v1/webhooks/hubspot/deal-close"
    req.url.query = ""
    assert (
        _canonical_request_uri(req)
        == "https://api.acme.com/api/v1/webhooks/hubspot/deal-close"
    )


def test_canonical_uri_uses_forwarded_host_when_trusted():
    from unittest.mock import MagicMock

    from app.api.v1.webhooks import _canonical_request_uri

    get_settings().trust_proxy_headers = True
    req = MagicMock()
    req.headers = {"Host": "api.example.com"}
    req.url.scheme = "http"
    req.url.netloc = "10.0.1.5:8000"
    req.url.path = "/api/v1/webhooks/hubspot/deal-close"
    req.url.query = "source=test%3Aprod"
    uri = _canonical_request_uri(req)
    assert uri.startswith("http://api.example.com/api/v1/webhooks/hubspot/deal-close")
    assert "source=test%3Aprod" in uri


def test_canonical_uri_preserves_scheme_host_when_untrusted():
    from unittest.mock import MagicMock

    from app.api.v1.webhooks import _canonical_request_uri

    get_settings().trust_proxy_headers = False
    req = MagicMock()
    req.headers = {}
    req.url.scheme = "https"
    req.url.netloc = "api.example.com"
    req.url.path = "/api/v1/webhooks/hubspot/deal-close"
    req.url.query = ""
    assert (
        _canonical_request_uri(req)
        == "https://api.example.com/api/v1/webhooks/hubspot/deal-close"
    )