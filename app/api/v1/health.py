"""Health probes — Redis, Celery, and external API connectivity."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.core.idempotency import get_redis_client
from app.core.logging import get_logger
from app.services.shopify_service import get_shopify_access_token
from app.workers.celery_app import celery_app

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


async def _check_redis() -> dict[str, Any]:
    try:
        r = get_redis_client()
        ok = await asyncio.to_thread(r.ping)
        return {"status": "ok" if ok else "degraded"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc)}


async def _check_celery() -> dict[str, Any]:
    try:
        # ping workers with a short timeout
        def _inspect() -> dict[str, Any]:
            inspector = celery_app.control.inspect(timeout=1.0)
            ping = inspector.ping() if inspector else None
            return {"ping": ping}

        result = await asyncio.to_thread(_inspect)
        ping = result.get("ping")
        if ping:
            return {"status": "ok", "workers": list(ping.keys())}
        return {"status": "degraded", "detail": "no workers responded"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc)}


async def _check_external(
    name: str,
    url: str,
    headers: dict[str, str] | None = None,
    *,
    method: str | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            if method == "POST":
                response = await client.post(url, headers=headers, json=json_body)
            else:
                # Prefer HEAD; fall back to GET on method-not-allowed
                response = await client.head(url, headers=headers)
                if response.status_code == 405:
                    response = await client.get(url, headers=headers)
            if response.status_code < 400:
                return {"status": "ok", "http_status": response.status_code}
            if response.status_code in (401, 403):
                # The endpoint is reachable but credentials are rejected —
                # an expired/rotated token is a real failure in production.
                return {"status": "auth_error", "http_status": response.status_code}
            if response.status_code < 500:
                return {"status": "degraded", "http_status": response.status_code}
            return {"status": "degraded", "http_status": response.status_code}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc)}


@router.get("/livez")
async def livez() -> JSONResponse:
    """Pure process liveness probe with zero external calls."""
    return JSONResponse(status_code=200, content={"status": "alive"})


@router.get("/readyz")
async def readyz() -> JSONResponse:
    """Core readiness probe checking Redis and Celery workers."""
    redis_status, celery_status = await asyncio.gather(_check_redis(), _check_celery())
    core_ok = (
        redis_status.get("status") == "ok" and celery_status.get("status") == "ok"
    )
    return JSONResponse(
        status_code=200 if core_ok else 503,
        content={
            "status": "ready" if core_ok else "not_ready",
            "checks": {"redis": redis_status, "celery": celery_status},
        },
    )


@router.get("/health")
async def health() -> JSONResponse:
    settings = get_settings()

    redis_status, celery_status = await asyncio.gather(_check_redis(), _check_celery())

    try:
        shopify_token = await get_shopify_access_token()
    except Exception as exc:  # noqa: BLE001
        shopify_token = ""
        logger.warning("health_shopify_token_failed", error=str(exc))

    hubspot, shopify, airtable = await asyncio.gather(
        _check_external(
            "hubspot",
            f"{settings.hubspot_api_base.rstrip('/')}/integrations/v1/me",
            headers={"Authorization": f"Bearer {settings.hubspot_access_token}"},
        ),
        _check_external(
            "shopify",
            settings.shopify_graphql_url,
            headers={
                "X-Shopify-Access-Token": shopify_token,
                "Content-Type": "application/json",
            },
            method="POST",
            json_body={"query": "{ shop { id } }"},
        ),
        _check_external(
            "airtable",
            f"{settings.airtable_api_base.rstrip('/')}/{settings.airtable_base_id}/{settings.airtable_table_name}",
            headers={"Authorization": f"Bearer {settings.airtable_api_key}"},
        ),
    )

    checks = {
        "redis": redis_status,
        "celery": celery_status,
        "hubspot": hubspot,
        "shopify": shopify,
        "airtable": airtable,
    }

    core_ok = (
        redis_status.get("status") == "ok" and celery_status.get("status") == "ok"
    )
    external_statuses = {c.get("status") for c in (hubspot, shopify, airtable)}
    externals_ok = external_statuses <= {"ok"}

    if not core_ok:
        status, code = "unhealthy", 503  # drain the pod / mark container unhealthy
    elif settings.environment == "production" and not externals_ok:
        # In production a rejected token / unreachable external API is a real
        # failure — fail the probe so the orchestrator drains and on-call sees it.
        status, code = "degraded", 503
    elif not externals_ok:
        # Development / demo: report degraded but stay available.
        status, code = "degraded", 200
    else:
        status, code = "healthy", 200

    return JSONResponse(
        status_code=code,
        content={
            "status": status,
            "service": settings.app_name,
            "version": settings.app_version,
            "checks": checks,
        },
    )
