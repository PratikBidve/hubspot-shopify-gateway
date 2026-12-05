"""Centralised application settings via pydantic-settings.

Fail-fast configuration contract
--------------------------------
* All unexpected configuration is rejected (``extra="forbid"``) so a typo,
  a stray dotenv key, or a misnamed Kubernetes Secret value cannot silently
  change behaviour.
* Secrets and production URLs have *no* working defaults. ``test-*``,
  ``demo-*`` and placeholder values are valid only in the matching
  ``development`` / ``demo`` environments. In ``production`` the application
  refuses to boot with missing, blank, placeholder or malformed
  configuration — before it opens a socket.
* ``demo`` has to be opted into explicitly (``ENVIRONMENT=demo``). There is
  no accidental fallback to demo- or test- behaviour.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_ENVIRONMENTS = ("development", "demo", "production")

# Substrings that mark a value as a placeholder rather than a real secret.
PLACEHOLDER_MARKERS = ("placeholder", "your-", "example")
# Values that must never reach production, whatever shape they take.
SECRET_MARKERS = ("test-", "demo-", *PLACEHOLDER_MARKERS)


def _contains_marker(value: str, markers: tuple[str, ...]) -> str | None:
    lowered = value.lower()
    for marker in markers:
        if marker in lowered:
            return marker
    return None


class ConfigValidationError(ValueError):
    """Raised when the application configuration is invalid for its environment."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
    )

    # App
    app_name: str = "TBC Integration Service"
    app_version: str = "3.0.0"
    debug: bool = False
    environment: str = "development"
    # Expose interactive API docs (/docs, /redoc). Auto-disabled in production.
    enable_docs: bool = True
    # Trust X-Forwarded-For / X-Real-IP / X-Forwarded-Proto ONLY when traffic
    # reaches this service exclusively through a trusted proxy / load balancer
    # that strips client-supplied versions of those headers. Default off.
    trust_proxy_headers: bool = False
    # Maximum inbound webhook body size in bytes (HubSpot payloads are small).
    max_body_bytes: int = 100_000

    # Webhook / Alert URLs
    error_webhook_url: str = ""
    success_webhook_url: str = ""
    alert_webhook_url: str = ""

    # Redis / Celery
    redis_url: str = "redis://redis:6379/0"

    # HubSpot
    hubspot_access_token: str = ""
    hubspot_client_secret: str = ""
    hubspot_api_base: str = "https://api.hubapi.com"
    hubspot_api_version: str = "2026-09"
    hubspot_target_dealstage: str = ""

    # Shopify
    shopify_store_url: str = ""
    shopify_access_token: str = ""
    shopify_client_id: str = ""
    shopify_client_secret: str = ""
    shopify_api_version: str = "2026-10"
    shopify_default_currency: str = "EUR"

    # Airtable
    airtable_api_key: str = ""
    airtable_base_id: str = ""
    airtable_table_name: str = "Inventory"
    airtable_api_base: str = "https://api.airtable.com/v0"

    # AI Enrichment
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    ai_enrichment_enabled: bool = True
    ai_model: str = "gpt-5-mini"
    anthropic_model: str = "claude-haiku-4-5"

    # Idempotency & Workflow
    idempotency_ttl_seconds: int = 86400  # 24 hours
    workflow_ttl_seconds: int = 86400  # 24 hours
    claim_stale_seconds: int = 300  # 5 minutes

    # Rate limiting
    rate_limit_requests: int = 30
    rate_limit_window_seconds: int = 60

    # ------------------------------------------------------------------ #
    # Validation
    # ------------------------------------------------------------------ #

    def _fail(self, message: str) -> None:
        raise ConfigValidationError(f"Invalid configuration: {message}")

    def _validate_secret(self, name: str, value: str, markers: tuple[str, ...]) -> None:
        if not value:
            self._fail(f"{name} must be set in environment '{self.environment}'")
        if len(value) < 8:
            self._fail(f"{name} is too short to be a real secret")
        marker = _contains_marker(value, markers)
        if marker:
            self._fail(
                f"{name} contains placeholder value '{marker}' which is not "
                f"allowed in environment '{self.environment}'"
            )

    def _validate_webhook_url(self, name: str, value: str, markers: tuple[str, ...]) -> None:
        if not value:
            self._fail(f"{name} must be set in environment '{self.environment}'")
        if not value.startswith("https://"):
            self._fail(f"{name} must be an https:// URL in environment '{self.environment}'")
        marker = _contains_marker(value, markers)
        if marker:
            self._fail(
                f"{name} contains placeholder '{marker!r}' which is not allowed "
                f"in environment '{self.environment}'"
            )

    def validate_config(self) -> None:
        """Validate the full configuration for the active environment.

        ``production`` rejects missing, blank, ``test-*`` / ``demo-*`` /
        placeholder or malformed values so a deployment cannot boot with
        credentials that silently fail at runtime. Also fails before the
        application opens a port (invoked from the API lifespan and the
        Celery worker).
        """
        env = self.environment
        if env not in APP_ENVIRONMENTS:
            self._fail(
                f"unknown ENVIRONMENT '{env}'; expected one of {', '.join(APP_ENVIRONMENTS)}"
            )

        # Validation that applies everywhere.
        if not self.redis_url.startswith(("redis://", "rediss://")):
            self._fail("redis_url must start with redis:// or rediss://")
        if not self.shopify_api_version:
            self._fail("shopify_api_version must be set")
        if self.idempotency_ttl_seconds < 60:
            self._fail("idempotency_ttl_seconds must be >= 60")
        if self.rate_limit_requests < 1 or self.rate_limit_window_seconds < 1:
            self._fail("rate_limit_requests/window must be >= 1")

        if env == "production":
            # Production talks to real services over TLS only.
            if not self.hubspot_api_base.startswith("https://"):
                self._fail("hubspot_api_base must be an https:// URL in production")
            if not self.airtable_api_base.startswith("https://"):
                self._fail("airtable_api_base must be an https:// URL in production")
            for name in (
                "hubspot_access_token",
                "hubspot_client_secret",
                "airtable_api_key",
            ):
                self._validate_secret(name, getattr(self, name), SECRET_MARKERS)
            has_oauth = bool(self.shopify_client_id or self.shopify_client_secret)
            if has_oauth:
                self._validate_secret("shopify_client_id", self.shopify_client_id, SECRET_MARKERS)
                self._validate_secret("shopify_client_secret", self.shopify_client_secret, SECRET_MARKERS)
                if self.shopify_access_token:
                    self._validate_secret("shopify_access_token", self.shopify_access_token, SECRET_MARKERS)
            elif self.shopify_access_token:
                self._validate_secret("shopify_access_token", self.shopify_access_token, SECRET_MARKERS)
            else:
                self._fail(
                    "Either shopify_access_token or shopify_client_id + shopify_client_secret "
                    "must be set in environment 'production'"
                )
            for name in ("error_webhook_url", "success_webhook_url", "alert_webhook_url"):
                self._validate_webhook_url(name, getattr(self, name), SECRET_MARKERS)
            if _contains_marker(self.shopify_store_url, ("example", "test-")):
                self._fail("shopify_store_url must be a real store domain in production")
            if _contains_marker(self.airtable_base_id, ("appTest", "test-")):
                self._fail("airtable_base_id must be a real Airtable base id in production")

        elif env == "demo":
            # The demo profile points at mock_server.py; demo-* tokens are expected.
            demo_markers = ("test-", *PLACEHOLDER_MARKERS)
            for name in (
                "hubspot_access_token",
                "hubspot_client_secret",
                "airtable_api_key",
            ):
                self._validate_secret(name, getattr(self, name), demo_markers)
            has_oauth = bool(self.shopify_client_id or self.shopify_client_secret)
            if has_oauth:
                self._validate_secret("shopify_client_id", self.shopify_client_id, demo_markers)
                self._validate_secret("shopify_client_secret", self.shopify_client_secret, demo_markers)
            elif self.shopify_access_token:
                self._validate_secret("shopify_access_token", self.shopify_access_token, demo_markers)
            else:
                self._fail(
                    "Either shopify_access_token or shopify_client_id + shopify_client_secret "
                    "must be set in environment 'demo'"
                )
        else:
            # development — accept test-* and example values so the project
            # boots from .env.example without real credentials, but never boot
            # with a blank secret.
            for name in (
                "hubspot_access_token",
                "hubspot_client_secret",
                "airtable_api_key",
            ):
                if not getattr(self, name):
                    self._fail(f"{name} must be set in environment 'development'")
            has_oauth = bool(self.shopify_client_id and self.shopify_client_secret)
            if not self.shopify_access_token and not has_oauth:
                self._fail(
                    "shopify_access_token or shopify_client_id + shopify_client_secret "
                    "must be set in environment 'development'"
                )

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        self.validate_config()
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.enable_docs and self.environment != "production"

    @property
    def shopify_graphql_url(self) -> str:
        base = self.shopify_store_url.rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = f"https://{base}"
        return f"{base}/admin/api/{self.shopify_api_version}/graphql.json"

    @property
    def shopify_rest_url(self) -> str:
        base = self.shopify_store_url.rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = f"https://{base}"
        return f"{base}/admin/api/{self.shopify_api_version}"


@lru_cache
def get_settings() -> Settings:
    return Settings()