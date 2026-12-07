"""Celery application factory."""

from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "hubspot_shopify_gateway",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    result_expires=3600,
    task_default_retry_delay=2,
    task_annotations={
        "app.workers.tasks.process_hubspot_deal": {
            "rate_limit": "30/m",
        }
    },
)

# Ensure tasks module is imported for registration
import app.workers.tasks  # noqa: F401
