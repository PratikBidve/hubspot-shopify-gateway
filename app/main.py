"""TBC Integration Service — FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1 import api_router
from app.api.v1.health import health as health_handler
from app.api.v1.health import livez as livez_handler
from app.api.v1.health import readyz as readyz_handler
from app.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.middleware.logging import LoggingMiddleware

# Ensure Celery app is initialised when API boots
from app.workers.celery_app import celery_app  # noqa: F401

configure_logging(json_logs=True)
logger = get_logger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast: never serve traffic against an invalid configuration.
    settings.validate_config()
    logger.info(
        "app_startup",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        docs_enabled=settings.docs_enabled,
    )
    yield
    logger.info("app_shutdown")


app = FastAPI(
    title=settings.app_name,
    description=(
        "Production-grade middleware bridging HubSpot deal-close events "
        "with Shopify Draft Orders and Airtable catalog validation."
    ),
    version=settings.app_version,
    lifespan=lifespan,
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)

app.add_middleware(LoggingMiddleware)
app.include_router(api_router)


@app.get("/", tags=["health"])
async def root():
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


# Canonical health probes at /health, /livez, /readyz (also under /api/v1/*)
app.add_api_route("/health", health_handler, methods=["GET"], tags=["health"])
app.add_api_route("/livez", livez_handler, methods=["GET"], tags=["health"])
app.add_api_route("/readyz", readyz_handler, methods=["GET"], tags=["health"])
