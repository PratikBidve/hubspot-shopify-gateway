from app.workers.celery_app import celery_app
from app.workers.tasks import process_hubspot_deal

__all__ = ["celery_app", "process_hubspot_deal"]
