"""Domain exceptions for the TBC Integration Service.

Retry taxonomy
--------------
``RetryableHTTPError``      — transient failures worth retrying with backoff:
                              connect/read timeouts, DNS / connection errors,
                              HTTP 408, HTTP 429 (honouring Retry-After) and
                              most 5xx responses.

``TerminalError`` (and its  — permanent failures that must NEVER be retried:
subclasses)                   400/401/403/404/409/422, schema / catalog
                              validation failures and missing / malformed
                              business data. These are alerted, persisted to
                              the dead-letter queue and cleared for manual
                              redrive instead of burning retry budget.
"""

from __future__ import annotations

from typing import Any


class TBCIntegrationError(Exception):
    """Base error for the integration pipeline."""


class RetryableHTTPError(TBCIntegrationError):
    """Transient HTTP failure (timeout, connect, 408, 429, 5xx).

    ``status_code`` is ``None`` for transport-level failures (timeouts,
    DNS, connection refused). ``retry_after`` is taken from the
    ``Retry-After`` response header when available.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: int | float | None = None,
        response: Any = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.response = response


class TerminalError(TBCIntegrationError):
    """Permanent failure — never retried, always alerted / queued for review."""


class PayloadValidationError(TerminalError):
    """Request body did not pass validation (schema / required fields)."""


class CatalogValidationError(TerminalError):
    """SKU missing, out of stock, or pricing rule violation."""

    def __init__(self, message: str, sku: str | None = None):
        super().__init__(message)
        self.sku = sku


class EnrichmentError(TerminalError):
    """AI enrichment failed to extract required structured fields."""


class ExternalAPIError(TerminalError):
    """Terminal (non-retryable) failure of an upstream API."""

    def __init__(self, message: str, status_code: int | None = None, service: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.service = service


class HubSpotAPIError(ExternalAPIError):
    """HubSpot API terminal failure."""


class ShopifyAPIError(ExternalAPIError):
    """Shopify API terminal failure."""


class AirtableAPIError(ExternalAPIError):
    """Airtable API terminal failure."""