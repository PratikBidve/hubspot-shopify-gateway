from unittest.mock import MagicMock, patch

from app.core.rate_limit import is_rate_limited


@patch("app.core.rate_limit.get_redis_client")
def test_under_rate_limit(mock_redis_cls):
    r = MagicMock()
    r.eval.return_value = 0
    mock_redis_cls.return_value = r
    assert is_rate_limited("1.2.3.4") is False
    mock_redis_cls.assert_called_once()
    r.eval.assert_called_once()


@patch("app.core.rate_limit.get_redis_client")
def test_over_rate_limit(mock_redis_cls):
    r = MagicMock()
    r.eval.return_value = 1
    mock_redis_cls.return_value = r
    assert is_rate_limited("1.2.3.4") is True
    r.eval.assert_called_once()
