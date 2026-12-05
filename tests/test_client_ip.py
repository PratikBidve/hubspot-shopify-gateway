"""Tests for proxy-aware client IP resolution.

``trust_proxy_headers`` is OFF by default (spoofing protection) — the two
trusted-proxy tests toggle the flag explicitly.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.config import get_settings
from app.core.net import get_client_ip


def _request(headers: dict[str, str] | None = None, host: str = "203.0.113.9") -> MagicMock:
    req = MagicMock()
    req.headers = headers or {}
    req.client = MagicMock()
    req.client.host = host
    return req


def test_prefers_x_forwarded_for_when_trusted():
    get_settings().trust_proxy_headers = True
    req = _request(headers={"X-Forwarded-For": "198.51.100.7, 10.0.0.1"})
    assert get_client_ip(req) == "198.51.100.7"


def test_falls_back_to_x_real_ip_when_trusted():
    get_settings().trust_proxy_headers = True
    req = _request(headers={"X-Real-IP": "198.51.100.8"})
    assert get_client_ip(req) == "198.51.100.8"


def test_ignores_proxy_headers_when_trust_disabled():
    # Default behaviour — spoofed X-Forwarded-For must NOT be honoured.
    get_settings().trust_proxy_headers = False
    req = _request(headers={"X-Forwarded-For": "198.51.100.7"})
    assert get_client_ip(req) == "203.0.113.9"


def test_falls_back_to_socket_peer():
    get_settings().trust_proxy_headers = False
    assert get_client_ip(_request()) == "203.0.113.9"