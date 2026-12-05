"""Workflow state machine + terminal failure / DLQ behaviour."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.core import workflow
from app.core.exceptions import (
    AirtableAPIError,
    CatalogValidationError,
    EnrichmentError,
    HubSpotAPIError,
    RetryableHTTPError,
    ShopifyAPIError,
    TerminalError,
)
from app.workers.tasks import retry_countdown


# ---------------------------------------------------------------------------
# Retry taxonomy — class hierarchy is the contract
# ---------------------------------------------------------------------------


def test_retryable_is_not_terminal():
    assert not issubclass(RetryableHTTPError, TerminalError)


def test_terminal_errors_are_terminal():
    for exc in (ShopifyAPIError, HubSpotAPIError, AirtableAPIError, CatalogValidationError, EnrichmentError):
        assert issubclass(exc, TerminalError)


def test_retry_countdown_honours_retry_after():
    exc = RetryableHTTPError("429", status_code=429, retry_after=90)
    assert retry_countdown(exc, attempt=3) == 90


def test_retry_countdown_falls_back_to_backoff():
    exc = RetryableHTTPError("timeout", status_code=None)
    assert retry_countdown(exc, attempt=0) == 1
    assert retry_countdown(exc, attempt=2) == 4
    assert retry_countdown(exc, attempt=4) == 16


# ---------------------------------------------------------------------------
# Workflow state machine
# ---------------------------------------------------------------------------


@patch("app.core.workflow.get_redis_client")
def test_claim_first_returns_true(mock_client):
    r = MagicMock()
    r.eval.return_value = "claimed"
    mock_client.return_value = r
    assert workflow.claim("deal1", "trace-1") is True
    r.eval.assert_called_once()


@patch("app.core.workflow.get_redis_client")
def test_claim_when_completed_returns_false(mock_client):
    r = MagicMock()
    r.eval.return_value = "completed"
    r.hgetall.return_value = {"status": workflow.WorkflowStatus.COMPLETED.value}
    mock_client.return_value = r
    assert workflow.claim("deal1") is False
    assert workflow.is_completed("deal1") is True


@patch("app.core.workflow.get_redis_client")
def test_record_and_read_draft_order(mock_client):
    r = MagicMock()
    mock_client.return_value = r
    workflow.record_draft_order("deal1", shopify_draft_order_id="gid://shopify/DraftOrder/42")
    r2 = MagicMock()
    r2.hgetall.return_value = {"status": "DRAFT_ORDER_CREATED", "shopify_draft_order_id": "gid://shopify/DraftOrder/42"}
    mock_client.return_value = r2
    assert workflow.get_draft_order_id("deal1") == "gid://shopify/DraftOrder/42"


@patch("app.core.workflow.get_redis_client")
@patch("app.core.dead_letter.get_redis_client")
def test_mark_failed_records_error(mock_dl, mock_workflow_client):
    r = MagicMock()
    mock_workflow_client.return_value = r
    workflow.mark_failed("deal1", "boom", attempts=5)
    # r.hset called with status FAILED + last_error
    call = r.hset.call_args
    assert call.kwargs["mapping"]["last_error"] == "boom"


# ---------------------------------------------------------------------------
# _fail_permanently orchestrates alert + DLQ + idempotency clear
# ---------------------------------------------------------------------------


@patch("app.workers.tasks._run")
@patch("app.workers.tasks.workflow.mark_failed")
@patch("app.workers.tasks.clear_idempotency_key")
@patch("app.workers.tasks.enqueue_terminal_failure")
def test_fail_permanently_side_effects(mock_enqueue, mock_clear, mock_mark, mock_run):
    from app.workers.tasks import _fail_permanently

    _fail_permanently("deal1", "trace", "bad token", "ShopifyAPIError", 0)
    mock_mark.assert_called_once()
    mock_clear.assert_called_once_with("deal1")
    mock_enqueue.assert_called_once_with("deal1", "bad token", error_type="ShopifyAPIError")
    assert mock_run.called


# ---------------------------------------------------------------------------
# Worker-level retry behaviour (eager Celery, no broker needed)
# ---------------------------------------------------------------------------


def _eager_task():
    from app.workers.celery_app import celery_app
    from app.workers.tasks import process_hubspot_deal

    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = False
    return process_hubspot_deal


def test_worker_terminal_error_is_not_retried():
    from celery.exceptions import MaxRetriesExceededError

    task = _eager_task()
    with (
        patch("app.workers.tasks.workflow.claim", return_value=True),
        patch("app.workers.tasks.workflow.is_completed", return_value=False),
        patch("app.workers.tasks.workflow.mark_failed"),
        patch("app.workers.tasks.clear_idempotency_key"),
        patch("app.workers.tasks.enqueue_terminal_failure"),
        patch(
            "app.workers.tasks._run",
            side_effect=[ShopifyAPIError("invalid access token", status_code=401), None],
        ),
        patch("app.workers.tasks.process_hubspot_deal.retry") as mock_retry,
    ):
        result = task.apply(args=["deal1"], kwargs={"trace_id": "t1"}, throw=False)

    assert result.failed()
    mock_retry.assert_not_called()  # terminal errors must never burn retries


def test_worker_retryable_error_retries_with_retry_after():
    from celery.exceptions import MaxRetriesExceededError

    task = _eager_task()
    with (
        patch("app.workers.tasks.workflow.claim", return_value=True),
        patch("app.workers.tasks.workflow.is_completed", return_value=False),
        patch("app.workers.tasks.workflow.mark_failed"),
        patch("app.workers.tasks.clear_idempotency_key"),
        patch("app.workers.tasks.enqueue_terminal_failure"),
        patch(
            "app.workers.tasks._run",
            side_effect=[
                RetryableHTTPError("rate limited", status_code=429, retry_after=30),
                None,
            ],
        ),
        patch(
            "app.workers.tasks.process_hubspot_deal.retry",
            side_effect=MaxRetriesExceededError(),
        ) as mock_retry,
    ):
        task.apply(args=["deal2"], kwargs={"trace_id": "t2"}, throw=False)

    mock_retry.assert_called_once()
    assert mock_retry.call_args.kwargs["countdown"] == 30  # honours Retry-After


# ---------------------------------------------------------------------------
# Dead-letter queue
# ---------------------------------------------------------------------------


@patch("app.core.dead_letter.get_redis_client")
def test_dlq_enqueues_json(mock_client):
    r = MagicMock()
    mock_client.return_value = r
    from app.core.dead_letter import enqueue_terminal_failure

    enqueue_terminal_failure("deal9", "boom", error_type="TerminalError")
    r.lpush.assert_called_once()
    # stored payload must be valid JSON
    import json

    payload = json.loads(r.lpush.call_args.args[1])
    assert payload["deal_id"] == "deal9"
    assert payload["error_type"] == "TerminalError"