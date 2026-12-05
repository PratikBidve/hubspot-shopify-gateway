"""Shared pytest fixtures."""

from __future__ import annotations

import os

import pytest

# Force a deterministic (non-production) environment BEFORE any app import.
environ = os.environ
environ["ENVIRONMENT"] = "development"
environ["TRUST_PROXY_HEADERS"] = "false"
environ["ENABLE_DOCS"] = "true"
environ["REDIS_PASSWORD"] = ""

# Ensure deterministic settings before app imports resolve env.
environ["HUBSPOT_CLIENT_SECRET"] = "test-hubspot-client-secret"
environ["HUBSPOT_ACCESS_TOKEN"] = "test-hubspot-token"
environ["SHOPIFY_STORE_URL"] = "example.myshopify.com"
environ["SHOPIFY_ACCESS_TOKEN"] = "test-shopify-token"
environ["AIRTABLE_API_KEY"] = "test-airtable-key"
environ["AIRTABLE_BASE_ID"] = "appTestBaseId"
environ["REDIS_URL"] = "redis://localhost:6379/0"
environ["ERROR_WEBHOOK_URL"] = "https://hook.eu1.make.com/test-error-hook"
environ["SUCCESS_WEBHOOK_URL"] = "https://hook.eu1.make.com/test-success-hook"
environ["ALERT_WEBHOOK_URL"] = "https://hook.eu1.make.com/test-alert-hook"
environ["AI_ENRICHMENT_ENABLED"] = "true"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    from app.config import get_settings
    from app.core import idempotency

    get_settings.cache_clear()
    # Reset the shared Redis connection pool so a settings reload (e.g. a
    # different REDIS_URL in a later test) rebuilds the pool against the
    # new URL instead of reusing the one bound to the previous settings.
    idempotency._connection_pool = None
    idempotency._connection_pool_url = None
    yield
    get_settings.cache_clear()
    idempotency._connection_pool = None
    idempotency._connection_pool_url = None