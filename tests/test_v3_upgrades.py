"""Focused unit tests for V3.0 (December 2026 Production Grade) upgrades."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
import respx
from httpx import ASGITransport, AsyncClient, Response

from app.config import ConfigValidationError, Settings, get_settings
from app.core import workflow
from app.core.exceptions import RetryableHTTPError
from app.core.security import compute_hubspot_v1_signature
from app.main import app
from app.schemas.hubspot import CompanyInfo, ContactInfo, DealBundle, LineItem
from app.schemas.shopify import (
    DraftOrderCustomer,
    DraftOrderLineItem,
    ShopifyDraftOrderInput,
)
from app.services import airtable_service, hubspot_service, shopify_service
from app.workers.tasks import _process_deal_async, process_hubspot_deal


# ---------------------------------------------------------------------------
# 1. Config: Shopify Client Credentials Grant + 2026 defaults
# ---------------------------------------------------------------------------


def _prod_base_kwargs() -> dict:
    return {
        "environment": "production",
        "hubspot_access_token": "pat-eu1-real-hubspot-token",
        "hubspot_client_secret": "real-hubspot-client-secret",
        "shopify_store_url": "tbc-prod.myshopify.com",
        "airtable_api_key": "patRealAirtableKey1234",
        "airtable_base_id": "appRealBase1234",
        "error_webhook_url": "https://hooks.tbc-ops.net/err",
        "success_webhook_url": "https://hooks.tbc-ops.net/ok",
        "alert_webhook_url": "https://hooks.tbc-ops.net/alert",
    }


def test_config_v3_defaults():
    settings = get_settings()
    assert settings.shopify_api_version == "2026-10"
    assert settings.hubspot_api_version == "2026-09"
    assert settings.ai_model == "gpt-5-mini"
    assert settings.anthropic_model == "claude-haiku-4-5"
    assert settings.shopify_default_currency == "EUR"


def test_production_accepts_shopify_client_credentials_without_legacy_token(monkeypatch):
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    kw = _prod_base_kwargs()
    kw["shopify_access_token"] = ""
    kw["shopify_client_id"] = "real-client-id-1234"
    kw["shopify_client_secret"] = "real-client-secret-1234"
    s = Settings(**kw)
    assert s.shopify_client_id == "real-client-id-1234"


def test_production_rejects_missing_both_shopify_auth_methods(monkeypatch):
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    kw = _prod_base_kwargs()
    kw["shopify_access_token"] = ""
    kw["shopify_client_id"] = ""
    kw["shopify_client_secret"] = ""
    with pytest.raises(ValueError, match="shopify_access_token"):
        Settings(**kw)


# ---------------------------------------------------------------------------
# 2. Shopify 2026-10 OAuth Client Credentials + Pure GraphQL + Reconcile
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_shopify_oauth_caches_and_refreshes_on_401(monkeypatch):
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid-12345678")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "csec-12345678")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "")
    get_settings.cache_clear()
    settings = get_settings()

    fake_redis = MagicMock()
    fake_redis.get.return_value = "stale-cached-token"

    token_route = respx.post("https://example.myshopify.com/admin/oauth/access_token").mock(
        return_value=Response(
            200,
            json={"access_token": "fresh-oauth-token", "expires_in": 3600},
        )
    )
    gql_route = respx.post(settings.shopify_graphql_url).mock(
        side_effect=[
            Response(401, json={"errors": "Unauthorized"}),
            Response(
                200,
                json={"data": {"customers": {"edges": [{"node": {"id": "gid://shopify/Customer/1"}}]}} },
            ),
        ]
    )

    with patch("app.services.shopify_service.get_redis_client", return_value=fake_redis):
        cid = await shopify_service.find_customer_by_email("a@b.co")

    assert cid == "gid://shopify/Customer/1"
    assert token_route.call_count == 1
    assert gql_route.call_count == 2
    # Verify no scope param sent to /admin/oauth/access_token
    form_body = token_route.calls[0].request.content.decode("utf-8")
    assert "scope=" not in form_body
    assert "grant_type=client_credentials" in form_body
    # Verify TTL = max(60, 3600 - 300) = 3300
    fake_redis.setex.assert_called_once_with(
        "shopify:oauth:token:example.myshopify.com", 3300, "fresh-oauth-token"
    )
    # Verify second GraphQL attempt used the refreshed token
    assert gql_route.calls[1].request.headers["X-Shopify-Access-Token"] == "fresh-oauth-token"


@pytest.mark.asyncio
@respx.mock
async def test_find_draft_order_reraises_retryable_http_error():
    settings = get_settings()
    respx.post(settings.shopify_graphql_url).mock(
        return_value=Response(429, headers={"Retry-After": "12"}, json={"errors": "rate limited"})
    )
    with pytest.raises(RetryableHTTPError) as exc_info:
        await shopify_service.find_draft_order_by_deal("999")
    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 12


def test_graphql_input_uses_non_deprecated_currency_pricing():
    payload = ShopifyDraftOrderInput(
        line_items=[DraftOrderLineItem(title="Box", quantity=2, price="10.00", sku="SKU-1")],
        customer=DraftOrderCustomer(id="gid://shopify/Customer/42", email="a@b.co"),
        tags=["hubspot-deal:100", "HubspotCompanyId-5"],
        presentment_currency_code="USD",
    )
    gql = payload.to_graphql_input(default_currency="EUR")
    assert gql["presentmentCurrencyCode"] == "USD"
    assert gql["purchasingEntity"] == {"customerId": "gid://shopify/Customer/42"}
    assert gql["tags"] == ["hubspot-deal:100", "HubspotCompanyId-5"]
    assert gql["lineItems"][0]["originalUnitPriceWithCurrency"] == {
        "amount": "10.00",
        "currencyCode": "USD",
    }
    assert "originalUnitPrice" not in gql["lineItems"][0]


# ---------------------------------------------------------------------------
# 3. HubSpot 2026-09 + Batch Webhooks + Stage Filter + Broker Blip Recovery
# ---------------------------------------------------------------------------


def test_pick_primary_company_recognizes_v4_and_2026_09():
    assert hubspot_service._pick_primary_company(
        [{"id": "10", "type": "other"}, {"id": "20", "type": "deal_to_company"}]
    ) == "20"
    assert hubspot_service._pick_primary_company(
        [{"toObjectId": 30, "associationTypes": [{"typeId": 5}]}]
    ) == "30"


@pytest.mark.asyncio
@respx.mock
async def test_fetch_line_items_batch_chunks_at_100():
    base = get_settings().hubspot_api_base.rstrip("/")
    route = respx.post(f"{base}/crm/objects/2026-09/line_items/batch/read").mock(
        return_value=Response(200, json={"results": [{"id": "1", "properties": {}}]})
    )
    ids = [str(i) for i in range(150)]
    results = await hubspot_service.fetch_line_items_batch(ids)
    assert route.call_count == 2
    assert len(results) == 2
    first_body = json.loads(route.calls[0].request.content)
    second_body = json.loads(route.calls[1].request.content)
    assert len(first_body["inputs"]) == 100
    assert len(second_body["inputs"]) == 50


def test_hubspot_legacy_v3_v4_path_helper(monkeypatch):
    monkeypatch.setenv("HUBSPOT_API_VERSION", "v3")
    get_settings.cache_clear()
    assert hubspot_service._crm_path("deals/1") == "/crm/v3/objects" if False else hubspot_service._crm_path("deals/1") == "/crm/v3/deals/1"
    assert hubspot_service._crm_path("deals/1/associations/companies", legacy_version="v4") == "/crm/v4/deals/1/associations/companies"


@pytest.mark.asyncio
async def test_webhook_batch_ingests_multiple_deals_and_filters_stage(monkeypatch):
    monkeypatch.setenv("HUBSPOT_TARGET_DEALSTAGE", "closedwon")
    get_settings.cache_clear()

    payload = [
        {"objectId": 101, "propertyName": "dealstage", "propertyValue": "closedwon"},
        {"objectId": 102, "propertyName": "dealstage", "propertyValue": "qualifiedtobuy"},
        {"objectId": 103, "propertyName": "dealstage", "propertyValue": "closedwon"},
        {"objectId": 101, "propertyName": "dealstage", "propertyValue": "closedwon"},  # batch dup
    ]
    body = json.dumps(payload).encode()
    sig = compute_hubspot_v1_signature(body)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", side_effect=[False, True]),
        patch("app.api.v1.webhooks.process_hubspot_deal.delay") as mock_delay,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={"Content-Type": "application/json", "X-HubSpot-Signature": sig},
            )

    assert resp.status_code == 202
    data = resp.json()
    assert data["accepted_count"] == 1
    assert data["duplicate_count"] == 1
    assert [r["deal_id"] for r in data["results"]] == ["101", "103"]
    mock_delay.assert_called_once()
    assert mock_delay.call_args.args[0] == "101"


@pytest.mark.asyncio
async def test_webhook_clears_idempotency_key_when_delay_raises():
    body = json.dumps({"deal_id": "505"}).encode()
    sig = compute_hubspot_v1_signature(body)
    transport = ASGITransport(app=app, raise_app_exceptions=False)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", return_value=False),
        patch("app.api.v1.webhooks.clear_idempotency_key") as mock_clear,
        patch(
            "app.api.v1.webhooks.process_hubspot_deal.delay",
            side_effect=RuntimeError("broker down"),
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={"Content-Type": "application/json", "X-HubSpot-Signature": sig},
            )

    assert resp.status_code == 500
    mock_clear.assert_called_once_with("505")


# ---------------------------------------------------------------------------
# 4. Double-Discount Fix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_double_discount_not_compounded():
    bundle = DealBundle(
        deal_id="d-disc-1",
        deal_name="Discounted Deal",
        discount_percentage=20.0,
        contact=ContactInfo(email="buyer@acme.test", first_name="A", last_name="B"),
        company=CompanyInfo(company_id="55", company_name="Acme"),
        line_items=[
            LineItem(sku="SKU-1", quantity=2, price=100.0, discount_percentage=20.0)
        ],
    )
    captured = {}

    async def _fake_reconcile(deal_id, draft_input):
        captured["draft_input"] = draft_input
        return (
            shopify_service.ShopifyDraftOrderResult(
                draft_order_id="gid://shopify/DraftOrder/1",
                total_price="160.00",
                customer_id="gid://shopify/Customer/1",
                status="OPEN",
            ),
            False,
        )

    with (
        patch("app.workers.tasks.workflow.get_draft_order_id", return_value=None),
        patch("app.workers.tasks.workflow.set_status"),
        patch("app.workers.tasks.workflow.record_draft_order"),
        patch("app.workers.tasks.workflow.mark_completed"),
        patch("app.workers.tasks.hubspot_service.extract_deal_bundle", return_value=bundle),
        patch("app.workers.tasks.ai_enrichment.enrich_deal", return_value=bundle),
        patch("app.workers.tasks.shopify_service.resolve_or_create_customer", return_value="gid://shopify/Customer/1"),
        patch("app.workers.tasks.airtable_service.validate_sku", return_value={"title": "Item", "catalog_price": 100.0}),
        patch("app.workers.tasks.shopify_service.reconcile_or_create_draft_order", side_effect=_fake_reconcile),
        patch("app.workers.tasks.send_success_webhook"),
    ):
        await _process_deal_async("d-disc-1", "trace-1")

    draft_input = captured["draft_input"]
    # Line item price discounted once: 100 * 0.8 = 80.00 (qty 2 = 160.00, NOT 128.00)
    assert draft_input.line_items[0].price == "80.00"
    assert draft_input.applied_discount is None


@pytest.mark.asyncio
async def test_deal_level_discount_applied_when_no_line_discounts():
    bundle = DealBundle(
        deal_id="d-disc-2",
        deal_name="Deal Level Discount",
        discount_percentage=15.0,
        contact=ContactInfo(email="buyer@acme.test", first_name="A", last_name="B"),
        company=CompanyInfo(company_id="55", company_name="Acme"),
        line_items=[
            LineItem(sku="SKU-1", quantity=2, price=100.0, discount_percentage=0.0)
        ],
    )
    captured = {}

    async def _fake_reconcile(deal_id, draft_input):
        captured["draft_input"] = draft_input
        return (
            shopify_service.ShopifyDraftOrderResult(
                draft_order_id="gid://shopify/DraftOrder/2",
                total_price="170.00",
                customer_id="gid://shopify/Customer/1",
                status="OPEN",
            ),
            False,
        )

    with (
        patch("app.workers.tasks.workflow.get_draft_order_id", return_value=None),
        patch("app.workers.tasks.workflow.set_status"),
        patch("app.workers.tasks.workflow.record_draft_order"),
        patch("app.workers.tasks.workflow.mark_completed"),
        patch("app.workers.tasks.hubspot_service.extract_deal_bundle", return_value=bundle),
        patch("app.workers.tasks.ai_enrichment.enrich_deal", return_value=bundle),
        patch("app.workers.tasks.shopify_service.resolve_or_create_customer", return_value="gid://shopify/Customer/1"),
        patch("app.workers.tasks.airtable_service.validate_sku", return_value={"title": "Item", "catalog_price": 100.0}),
        patch("app.workers.tasks.shopify_service.reconcile_or_create_draft_order", side_effect=_fake_reconcile),
        patch("app.workers.tasks.send_success_webhook"),
    ):
        await _process_deal_async("d-disc-2", "trace-2")

    draft_input = captured["draft_input"]
    assert draft_input.line_items[0].price == "100.00"
    assert draft_input.applied_discount is not None
    assert draft_input.applied_discount.value == "15.0"


# ---------------------------------------------------------------------------
# 5. Worker In-Flight Lock + AI Retry + Health Probes + DLQ + Airtable
# ---------------------------------------------------------------------------


def test_worker_skips_when_in_flight_on_another_worker():
    with (
        patch("app.workers.tasks.workflow.claim", return_value=False),
        patch("app.workers.tasks.workflow.is_completed", return_value=False),
        patch("app.workers.tasks._run") as mock_run,
    ):
        res = process_hubspot_deal.apply(args=["deal-inf"], kwargs={"trace_id": "t-new"}).get()
    assert res["status"] == "in_flight"
    mock_run.assert_not_called()


@patch("app.core.workflow.get_redis_client")
def test_workflow_claim_outcomes(mock_client):
    r = MagicMock()
    mock_client.return_value = r

    r.eval.return_value = b"reclaimed_same_trace"
    assert workflow.claim("d1", "t1") is True

    r.eval.return_value = b"reclaimed_stale"
    assert workflow.claim("d1", "t2") is True

    r.eval.return_value = b"in_flight"
    assert workflow.claim("d1", "t3") is False


@pytest.mark.asyncio
async def test_ai_enrichment_reraises_retryable_http_error(monkeypatch):
    from app.services import ai_enrichment

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-12345678")
    get_settings.cache_clear()
    bundle = DealBundle(deal_id="d-ai", deal_name="Unstructured deal", line_items=[])

    with patch(
        "app.services.ai_enrichment._call_openai",
        side_effect=RetryableHTTPError("429", status_code=429, retry_after=15),
    ):
        with pytest.raises(RetryableHTTPError) as exc_info:
            await ai_enrichment.enrich_deal(bundle)
    assert exc_info.value.retry_after == 15


@pytest.mark.asyncio
async def test_livez_and_readyz_endpoints():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        live = await client.get("/livez")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        with (
            patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
            patch("app.api.v1.health._check_celery", return_value={"status": "ok", "workers": ["w1"]}),
        ):
            ready = await client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"

        with (
            patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
            patch("app.api.v1.health._check_celery", return_value={"status": "degraded"}),
        ):
            not_ready = await client.get("/readyz")
        assert not_ready.status_code == 503
        assert not_ready.json()["status"] == "not_ready"


@patch("app.core.dead_letter.get_redis_client")
def test_dlq_drain_uses_atomic_rpop(mock_client):
    from app.core.dead_letter import DLQ_KEY, drain

    r = MagicMock()
    r.rpop.side_effect = [json.dumps({"deal_id": "1"}), json.dumps({"deal_id": "2"}), None]
    mock_client.return_value = r

    entries = drain(limit=10)
    assert [e["deal_id"] for e in entries] == ["1", "2"]
    assert r.rpop.call_count == 3
    r.rpop.assert_called_with(DLQ_KEY)
    r.ltrim.assert_not_called()


@pytest.mark.asyncio
@respx.mock
async def test_airtable_escapes_backslash_before_quote():
    settings = get_settings()
    url = f"{settings.airtable_api_base.rstrip('/')}/{settings.airtable_base_id}/{settings.airtable_table_name}"
    route = respx.get(url).mock(return_value=Response(200, json={"records": []}))
    await airtable_service.query_sku("A\\B'C")
    formula = route.calls[0].request.url.params["filterByFormula"]
    assert "A\\\\B\\'C" in formula
