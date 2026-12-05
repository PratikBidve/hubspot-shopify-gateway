"""Alert / success / error webhook notifications."""

from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


async def _post(url: str, payload: dict[str, Any], kind: str) -> None:
    if not url or "placeholder" in url:
        logger.info("webhook_skipped", kind=kind, reason="placeholder_url")
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            logger.info("webhook_sent", kind=kind, status_code=response.status_code)
    except httpx.HTTPError as exc:
        logger.error("webhook_failed", kind=kind, error=str(exc))


async def send_error_webhook(error_message: str, *, deal_id: str | None = None) -> None:
    settings = get_settings()
    await _post(
        settings.error_webhook_url,
        {"error": error_message, "deal_id": deal_id},
        "error",
    )


async def send_success_webhook(webhook_data: dict[str, Any]) -> None:
    settings = get_settings()
    await _post(settings.success_webhook_url, webhook_data, "success")


async def send_alert_webhook(
    message: str,
    *,
    deal_id: str | None = None,
    sku: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Dispatch alert notification webhook (catalog / stock failures)."""
    settings = get_settings()
    payload: dict[str, Any] = {
        "alert": message,
        "deal_id": deal_id,
        "sku": sku,
        "severity": "high",
    }
    if extra:
        payload.update(extra)
    url = settings.alert_webhook_url or settings.error_webhook_url
    await _post(url, payload, "alert")
