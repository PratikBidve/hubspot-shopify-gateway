"""Fail-fast configuration validation tests."""

from __future__ import annotations

import os

import pytest

from pydantic import ValidationError

from app.config import ConfigValidationError, Settings


def _base_env() -> dict[str, str]:
    return {
        "ENVIRONMENT": "production",
        "HUBSPOT_ACCESS_TOKEN": "pat-1234567890abcdef",
        "HUBSPOT_CLIENT_SECRET": "sec-1234567890abcdef",
        "SHOPIFY_ACCESS_TOKEN": "shpat_1234567890abcdef",
        "SHOPIFY_STORE_URL": "acme.myshopify.com",
        "AIRTABLE_API_KEY": "patAirtable1234567890",
        "AIRTABLE_BASE_ID": "appRealBase123456",
        "ERROR_WEBHOOK_URL": "https://hook.eu1.make.com/real-error-hook-abc",
        "SUCCESS_WEBHOOK_URL": "https://hook.eu1.make.com/real-success-hook-abc",
        "ALERT_WEBHOOK_URL": "https://hook.eu1.make.com/real-alert-hook-abc",
        "REDIS_URL": "redis://:s3cret@redis-service:6379/0",
    }


def test_production_accepts_real_values():
    Settings(_env_file=None, **_base_env())


@pytest.mark.parametrize(
    "override",
    [
        {"HUBSPOT_CLIENT_SECRET": "test-hubspot-client-secret"},
        {"HUBSPOT_ACCESS_TOKEN": "test-hubspot-token"},
        {"SHOPIFY_ACCESS_TOKEN": "demo-shopify-token"},
        {"AIRTABLE_API_KEY": "your-airtable-key"},
        {"HUBSPOT_CLIENT_SECRET": ""},
    ],
)
def test_production_rejects_test_demo_placeholder_or_blank(override):
    env = _base_env()
    env.update(override)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_production_rejects_placeholder_webhook():
    env = _base_env()
    env["ERROR_WEBHOOK_URL"] = "https://hook.eu1.make.com/your-error-hook"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_production_rejects_non_https_api():
    env = _base_env()
    env["HUBSPOT_API_BASE"] = "http://api.hubapi.com"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_production_rejects_example_store():
    env = _base_env()
    env["SHOPIFY_STORE_URL"] = "example.myshopify.com"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_demo_accepts_demo_tokens():
    env = _base_env()
    env["ENVIRONMENT"] = "demo"
    env["HUBSPOT_ACCESS_TOKEN"] = "demo-hubspot-token"
    env["HUBSPOT_CLIENT_SECRET"] = "demo-hubspot-secret"
    env["SHOPIFY_ACCESS_TOKEN"] = "demo-shopify-token"
    env["AIRTABLE_API_KEY"] = "demo-airtable-key"
    env["SHOPIFY_STORE_URL"] = "http://mock-api:9000"
    env["HUBSPOT_API_BASE"] = "http://mock-api:9000"
    env["AIRTABLE_API_BASE"] = "http://mock-api:9000/v0"
    Settings(_env_file=None, **env)


def test_demo_rejects_test_tokens():
    env = _base_env()
    env["ENVIRONMENT"] = "demo"
    env["SHOPIFY_STORE_URL"] = "http://mock-api:9000"
    env["HUBSPOT_API_BASE"] = "http://mock-api:9000"
    env["AIRTABLE_API_BASE"] = "http://mock-api:9000/v0"
    env["HUBSPOT_ACCESS_TOKEN"] = "test-hubspot-token"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_development_accepts_test_values():
    env = _base_env()
    env["ENVIRONMENT"] = "development"
    env["HUBSPOT_ACCESS_TOKEN"] = "test-hubspot-token"
    env["HUBSPOT_CLIENT_SECRET"] = "test-hubspot-client-secret"
    env["SHOPIFY_ACCESS_TOKEN"] = "test-shopify-token"
    env["AIRTABLE_API_KEY"] = "test-airtable-key"
    Settings(_env_file=None, **env)


def test_unknown_environment_rejected():
    env = _base_env()
    env["ENVIRONMENT"] = "staging"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_extra_configuration_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, totally_unknown_field="nope")


def test_trust_proxy_headers_defaults_off():
    s = Settings(_env_file=None, **_base_env())
    assert s.trust_proxy_headers is False


def test_docs_disabled_in_production():
    s = Settings(_env_file=None, **_base_env())
    assert s.docs_enabled is False
    s.environment = "development"
    assert s.docs_enabled is True


def test_config_validation_error_type():
    env = _base_env()
    env["HUBSPOT_CLIENT_SECRET"] = "test-hubspot-client-secret"
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, **env)
    assert any("configuration" in str(err).lower() for err in exc_info.value.errors())


def test_validate_config_raises_directly():
    env = _base_env()
    env["HUBSPOT_CLIENT_SECRET"] = "test-hubspot-client-secret"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)