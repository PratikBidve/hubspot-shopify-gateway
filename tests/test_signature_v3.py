"""Tests for HubSpot signature v3 (timestamp + full-URI HMAC) and replay protection."""

from __future__ import annotations

import time

import pytest

from app.core.security import (
    compute_hubspot_v3_signature,
    compute_hubspot_v1_signature,
    verify_hubspot_signature,
)

METHOD = "POST"
URI = "https://example.com/api/v1/webhooks/hubspot/deal-close?source=test%3Aprod"
BODY = b'{"deal_id":"5555","subscription_type":"deal.propertyChange"}'
SECRET = "test-hubspot-client-secret"


def _now_ms() -> int:
    return int(time.time() * 1000)


def test_v3_signature_valid():
    ts = _now_ms()
    sig = compute_hubspot_v3_signature(method=METHOD, request_uri=URI, body=BODY, timestamp=ts)
    assert verify_hubspot_signature(
        BODY, sig, client_secret=SECRET, method=METHOD, request_uri=URI, timestamp=str(ts)
    )


def test_v3_signature_with_encoded_query_matches_normalized_uri():
    # Signature computed over the decoded form must verify against the
    # raw (percent-encoded) URI as received on the wire.
    ts = _now_ms()
    sig = compute_hubspot_v3_signature(
        method=METHOD, request_uri=URI, body=BODY, timestamp=ts, client_secret=SECRET
    )
    raw_uri = "https://example.com/api/v1/webhooks/hubspot/deal-close?source=test%3Aprod"
    assert verify_hubspot_signature(
        BODY, sig, client_secret=SECRET, method=METHOD, request_uri=raw_uri, timestamp=str(ts)
    )


def test_v3_signature_rejects_tampered_body():
    ts = _now_ms()
    sig = compute_hubspot_v3_signature(method=METHOD, request_uri=URI, body=BODY, timestamp=ts)
    tampered = BODY.replace(b"5555", b"6666")
    assert (
        verify_hubspot_signature(
            tampered, sig, client_secret=SECRET, method=METHOD, request_uri=URI, timestamp=str(ts)
        )
        is False
    )


def test_v3_signature_rejects_stale_timestamp_replay():
    ts = _now_ms() - 400_000  # older than 5 minutes
    sig = compute_hubspot_v3_signature(method=METHOD, request_uri=URI, body=BODY, timestamp=ts)
    assert (
        verify_hubspot_signature(
            BODY, sig, client_secret=SECRET, method=METHOD, request_uri=URI, timestamp=str(ts)
        )
        is False
    )


def test_v3_signature_rejects_future_timestamp():
    ts = _now_ms() + 120_000  # beyond allowed forward skew
    sig = compute_hubspot_v3_signature(method=METHOD, request_uri=URI, body=BODY, timestamp=ts)
    assert (
        verify_hubspot_signature(
            BODY, sig, client_secret=SECRET, method=METHOD, request_uri=URI, timestamp=str(ts)
        )
        is False
    )


def test_v3_signature_rejects_bad_timestamp_value():
    sig = compute_hubspot_v3_signature(
        method=METHOD, request_uri=URI, body=BODY, timestamp=_now_ms()
    )
    assert (
        verify_hubspot_signature(
            BODY, sig, client_secret=SECRET, method=METHOD, request_uri=URI, timestamp="not-a-ts"
        )
        is False
    )


def test_v3_requires_context_when_timestamp_supplied():
    ts = _now_ms()
    sig = compute_hubspot_v3_signature(method=METHOD, request_uri=URI, body=BODY, timestamp=ts)
    assert verify_hubspot_signature(BODY, sig, client_secret=SECRET, timestamp=str(ts)) is False


def test_v1_still_valid_without_timestamp():
    sig = compute_hubspot_v1_signature(BODY, client_secret=SECRET)
    assert verify_hubspot_signature(BODY, sig, client_secret=SECRET) is True
