"""Unit tests for HubSpot HMAC verification and idempotency keys."""

from unittest.mock import MagicMock, patch

from app.core.idempotency import (
    clear_idempotency_key,
    idempotency_key,
    is_duplicate,
)
from app.core.security import compute_hubspot_v1_signature, verify_hubspot_signature


def test_valid_v1_signature():
    body = b'{"deal_id":"1"}'
    sig = compute_hubspot_v1_signature(body, client_secret="secret")
    assert verify_hubspot_signature(body, sig, client_secret="secret") is True


def test_invalid_signature():
    assert verify_hubspot_signature(b"{}", "nope", client_secret="secret") is False


def test_missing_signature():
    assert verify_hubspot_signature(b"{}", None, client_secret="secret") is False


def test_idempotency_key_format():
    assert idempotency_key("abc") == "idempotency:hubspot:abc"


@patch("app.core.idempotency.get_redis_client")
def test_first_call_is_not_duplicate(mock_redis):
    r = MagicMock()
    r.set.return_value = True
    mock_redis.return_value = r
    assert is_duplicate("deal_123") is False
    r.set.assert_called_once()
    args, kwargs = r.set.call_args
    assert args[0] == "idempotency:hubspot:deal_123"
    assert kwargs["nx"] is True


@patch("app.core.idempotency.get_redis_client")
def test_second_call_is_duplicate(mock_redis):
    r = MagicMock()
    r.set.return_value = None
    mock_redis.return_value = r
    assert is_duplicate("deal_123") is True


@patch("app.core.idempotency.get_redis_client")
def test_clear_removes_key(mock_redis):
    r = MagicMock()
    mock_redis.return_value = r
    clear_idempotency_key("deal_123")
    r.delete.assert_called_once_with("idempotency:hubspot:deal_123")
