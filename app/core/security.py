"""HubSpot webhook HMAC signature verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Max age of the X-HubSpot-Request-Timestamp before a request is rejected (5 min)
V3_MAX_TIMESTAMP_AGE_MS = 300_000
# Allow small forward clock skew between HubSpot and this service
V3_MAX_FUTURE_SKEW_MS = 60_000

# Characters HubSpot URL-decodes in the query string before signing (v3)
V3_URI_DECODE_MAP = {
    "%3A": ":",
    "%2F": "/",
    "%3F": "?",
    "%40": "@",
    "%21": "!",
    "%24": "$",
    "%27": "'",
    "%28": "(",
    "%29": ")",
    "%2A": "*",
    "%2C": ",",
    "%3B": ";",
}


def _normalize_request_uri(uri: str) -> str:
    """Normalize the request URI exactly as HubSpot does before signing (v3)."""
    uri = uri.split("#", 1)[0]  # drop fragment
    if "?" in uri:
        path, _, query = uri.partition("?")
        for encoded, decoded in V3_URI_DECODE_MAP.items():
            query = query.replace(encoded, decoded)
        return f"{path}?{query}"
    return uri


def _verify_v3(
    request_body: bytes,
    signature: str,
    *,
    client_secret: str,
    method: str,
    request_uri: str,
    timestamp: str,
    max_timestamp_age_ms: int = V3_MAX_TIMESTAMP_AGE_MS,
) -> bool:
    """
    Verify HubSpot signature v3.

    Signed string is ``HTTP_METHOD + FULL_URI + RAW_BODY + TIMESTAMP``,
    HMAC-SHA256 keyed with the client secret, base64-encoded. Reject
    requests whose timestamp is older than 5 minutes (replay protection).
    """
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        logger.warning("hubspot_signature_v3_bad_timestamp")
        return False

    now_ms = int(time.time() * 1000)
    if now_ms - ts > max_timestamp_age_ms or ts - now_ms > V3_MAX_FUTURE_SKEW_MS:
        logger.warning(
            "hubspot_signature_v3_stale_timestamp",
            age_ms=now_ms - ts,
            max_age_ms=max_timestamp_age_ms,
        )
        return False

    raw_string = f"{method}{_normalize_request_uri(request_uri)}{request_body.decode('utf-8')}{ts}"
    expected = base64.b64encode(
        hmac.new(
            client_secret.encode("utf-8"),
            raw_string.encode("utf-8"),
            hashlib.sha256,
        ).digest()
    ).decode("utf-8")
    return hmac.compare_digest(expected, signature)


def verify_hubspot_signature(
    request_body: bytes,
    signature: str | None,
    *,
    client_secret: str | None = None,
    method: str | None = None,
    request_uri: str | None = None,
    timestamp: str | None = None,
    max_timestamp_age_ms: int = V3_MAX_TIMESTAMP_AGE_MS,
) -> bool:
    """
    Verify HubSpot v1/v2/v3 style HMAC signatures.

    HubSpot sends ``X-HubSpot-Signature`` (v1: SHA-256 hex of secret+body,
    v2: HMAC-SHA256 hex of secret+body) or ``X-HubSpot-Signature-V3``
    (base64 HMAC-SHA256 over method + full URI + body + timestamp, which
    also carries ``X-HubSpot-Request-Timestamp`` for replay protection).

    When a ``timestamp`` is supplied the request is verified against the
    v3 scheme only (with a 5-minute freshness window); otherwise the legacy
    v1/v2 schemes are checked.

    Returns True if the signature is valid.
    """
    if not signature:
        logger.warning("hubspot_signature_missing")
        return False

    settings = get_settings()
    secret = client_secret if client_secret is not None else settings.hubspot_client_secret
    if not secret:
        logger.error("hubspot_client_secret_not_configured")
        return False

    # v3: requires method + full URI + timestamp
    if timestamp is not None:
        if not method or not request_uri:
            logger.error("hubspot_signature_v3_missing_context")
            return False
        return _verify_v3(
            request_body,
            signature,
            client_secret=secret,
            method=method,
            request_uri=request_uri,
            timestamp=timestamp,
            max_timestamp_age_ms=max_timestamp_age_ms,
        )

    # v1: SHA-256 hex digest of (client_secret + request_body)
    source_string = secret.encode("utf-8") + request_body
    v1_hash = hashlib.sha256(source_string).hexdigest()
    if hmac.compare_digest(v1_hash, signature.lower()):
        return True

    # Also accept uppercase hex
    if (
        hmac.compare_digest(v1_hash.upper(), signature.upper())
        and all(c in "0123456789abcdefABCDEF" for c in signature)
        and len(signature) == 64
    ):
        return True

    # v2: HMAC-SHA256 hex of body using secret as key
    v2_hmac = hmac.new(
        secret.encode("utf-8"),
        request_body,
        hashlib.sha256,
    ).hexdigest()
    if hmac.compare_digest(v2_hmac, signature.lower()):
        return True

    logger.warning("hubspot_signature_invalid", signature_prefix=signature[:12])
    return False


def compute_hubspot_v1_signature(body: bytes, client_secret: str | None = None) -> str:
    """Helper used by tests to generate a valid v1 signature."""
    settings = get_settings()
    secret = client_secret if client_secret is not None else settings.hubspot_client_secret
    return hashlib.sha256(secret.encode("utf-8") + body).hexdigest()


def compute_hubspot_v3_signature(
    *,
    method: str,
    request_uri: str,
    body: bytes,
    timestamp: str | int,
    client_secret: str | None = None,
) -> str:
    """Helper used by tests to generate a valid v3 signature."""
    settings = get_settings()
    secret = client_secret if client_secret is not None else settings.hubspot_client_secret
    raw_string = f"{method}{_normalize_request_uri(request_uri)}{body.decode('utf-8')}{timestamp}"
    return base64.b64encode(
        hmac.new(secret.encode("utf-8"), raw_string.encode("utf-8"), hashlib.sha256).digest()
    ).decode("utf-8")
