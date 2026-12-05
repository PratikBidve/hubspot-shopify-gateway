"""Health probe honesty — auth errors and external failures matter."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app


@pytest.mark.asyncio
async def test_health_is_healthy_when_everything_ok():
    from unittest.mock import patch

    transport = ASGITransport(app=app)
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
        patch(
            "app.api.v1.health._check_celery",
            return_value={"status": "ok", "workers": ["w1"]},
        ),
        patch(
            "app.api.v1.health._check_external",
            return_value={"status": "ok", "http_status": 200},
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


@pytest.mark.asyncio
async def test_health_unhealthy_without_workers():
    from unittest.mock import patch

    transport = ASGITransport(app=app)
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
        patch("app.api.v1.health._check_celery", return_value={"status": "degraded"}),
        patch(
            "app.api.v1.health._check_external",
            return_value={"status": "ok", "http_status": 200},
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unhealthy"


@pytest.mark.asyncio
async def test_health_degraded_but_available_in_development():
    from unittest.mock import patch

    get_settings().environment = "development"
    transport = ASGITransport(app=app)
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
        patch(
            "app.api.v1.health._check_celery",
            return_value={"status": "ok", "workers": ["w1"]},
        ),
        patch(
            "app.api.v1.health._check_external",
            return_value={"status": "auth_error", "http_status": 401},
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "degraded"
    assert resp.json()["checks"]["hubspot"]["status"] == "auth_error"


@pytest.mark.asyncio
async def test_health_fails_probe_in_production_on_auth_error():
    from unittest.mock import patch

    get_settings().environment = "production"
    transport = ASGITransport(app=app)
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
        patch(
            "app.api.v1.health._check_celery",
            return_value={"status": "ok", "workers": ["w1"]},
        ),
        patch(
            "app.api.v1.health._check_external",
            return_value={"status": "auth_error", "http_status": 401},
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["status"] == "degraded"