"""Comprehensive pipeline tests — fully mocked HubSpot / Shopify / Airtable."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient, Response

from app.core.security import compute_hubspot_v1_signature, compute_hubspot_v3_signature
from app.main import app
from app.schemas.hubspot import CompanyInfo, ContactInfo, DealBundle, LineItem
from app.schemas.shopify import ShopifyDraftOrderResult
from app.workers.tasks import _process_deal_async


def patch_workflow(**return_values):
    """Return a context manager mocking the Redis workflow state machine."""
    from unittest.mock import MagicMock, patch

    from app.core import workflow as workflow_module

    defaults = {
        "get_draft_order_id": None,
        "set_status": None,
        "record_draft_order": None,
        "mark_completed": None,
    }
    targets = {
        name: MagicMock(return_value=return_values.get(name, value))
        for name, value in defaults.items()
    }
    return patch.multiple(workflow_module, **targets)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _sign(body: bytes) -> str:
    return compute_hubspot_v1_signature(body)


# ---------------------------------------------------------------------------
# Webhook ingestion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_signature():
    body = json.dumps({"deal_id": "1001"}).encode()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
            patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        ):
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature": "deadbeef",
                },
            )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_webhook_accepts_and_enqueues_task():
    body = json.dumps({"deal_id": "2002", "subscription_type": "deal.propertyChange"}).encode()
    sig = _sign(body)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", return_value=False) as mock_dup,
        patch("app.api.v1.webhooks.process_hubspot_deal.delay") as mock_delay,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature": sig,
                },
            )

    assert resp.status_code == 202
    data = resp.json()
    assert data["status"] == "accepted"
    assert data["deal_id"] == "2002"
    assert "trace_id" in data
    mock_dup.assert_called_once_with("2002")
    mock_delay.assert_called_once()
    assert mock_delay.call_args.args[0] == "2002"


@pytest.mark.asyncio
async def test_webhook_duplicate_returns_200():
    body = json.dumps({"deal_id": "3003"}).encode()
    sig = _sign(body)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", return_value=True),
        patch("app.api.v1.webhooks.process_hubspot_deal.delay") as mock_delay,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature": sig,
                },
            )

    assert resp.status_code == 200
    assert resp.json()["status"] == "duplicate"
    mock_delay.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_batch_hubspot_payload():
    body = json.dumps(
        [{"objectId": 4242, "subscriptionType": "deal.propertyChange", "propertyName": "dealstage"}]
    ).encode()
    sig = _sign(body)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", return_value=False),
        patch("app.api.v1.webhooks.process_hubspot_deal.delay") as mock_delay,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature": sig,
                },
            )

    assert resp.status_code == 202
    assert resp.json()["deal_id"] == "4242"
    mock_delay.assert_called_once()


@pytest.mark.asyncio
async def test_webhook_accepts_v3_signature():
    import time

    body = json.dumps({"deal_id": "4004", "subscription_type": "deal.propertyChange"}).encode()
    ts = str(int(time.time() * 1000))
    uri = "http://test/api/v1/webhooks/hubspot/deal-close"
    sig = compute_hubspot_v3_signature(method="POST", request_uri=uri, body=body, timestamp=ts)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
        patch("app.api.v1.webhooks.is_duplicate", return_value=False),
        patch("app.api.v1.webhooks.process_hubspot_deal.delay") as mock_delay,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature-V3": sig,
                    "X-HubSpot-Request-Timestamp": ts,
                },
            )

    assert resp.status_code == 202
    assert resp.json()["deal_id"] == "4004"
    mock_delay.assert_called_once()


@pytest.mark.asyncio
async def test_webhook_rejects_stale_v3_replay():
    import time

    body = json.dumps({"deal_id": "5005"}).encode()
    ts = str(int(time.time() * 1000) - 400_000)
    uri = "http://test/api/v1/webhooks/hubspot/deal-close"
    sig = compute_hubspot_v3_signature(method="POST", request_uri=uri, body=body, timestamp=ts)
    transport = ASGITransport(app=app)

    with (
        patch("app.api.v1.webhooks.is_rate_limited", return_value=False),
        patch("app.api.v1.webhooks.workflow.initialize", return_value=None),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/webhooks/hubspot/deal-close",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-HubSpot-Signature-V3": sig,
                    "X-HubSpot-Request-Timestamp": ts,
                },
            )

    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_endpoint_reports_checks():
    transport = ASGITransport(app=app)
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "ok"}),
        patch("app.api.v1.health._check_celery", return_value={"status": "ok", "workers": ["w1"]}),
        patch(
            "app.api.v1.health._check_external",
            return_value={"status": "ok", "http_status": 200},
        ),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert "redis" in body["checks"]
    assert "celery" in body["checks"]


@pytest.mark.asyncio
async def test_root_ok():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# End-to-end pipeline (mocked externals)
# ---------------------------------------------------------------------------


def _sample_bundle(*, missing_sku: bool = False) -> DealBundle:
    return DealBundle(
        deal_id="9001",
        deal_name="Acme Burger Box Order",
        amount=250.0,
        billing_address="1 Main",
        billing_city="Amsterdam",
        billing_country="NL",
        billing_postal_code="1011AB",
        delivery_address="1 Main",
        delivery_city="Amsterdam",
        delivery_country="Netherlands",
        delivery_zip="1011AB",
        payment_condition="Net 30",
        company=CompanyInfo(
            company_id="c1",
            company_name="Acme Corp",
            company_address="1 Main",
            company_city="Amsterdam",
            company_country="NL",
        ),
        contact=ContactInfo(
            email="buyer@acme.test",
            first_name="Ada",
            last_name="Buyer",
            phone="+310000000",
            contact_id="ct1",
        ),
        line_items=[
            LineItem(
                sku="" if missing_sku else "BB-1067521",
                quantity=10,
                title="Burger Box-1067521 Premium",
                price=12.5,
                discount_percentage=5.0,
                hubspot_line_item_id="li1",
            )
        ],
        raw_payload={
            "deal": {"properties": {"dealname": "Acme Burger Box Order"}},
            "line_items": [
                {
                    "properties": {
                        "hs_sku": "" if missing_sku else "BB-1067521",
                        "name": "Burger Box-1067521 Premium",
                        "quantity": "10",
                        "price": "12.5",
                    }
                }
            ],
        },
    )


@pytest.mark.asyncio
async def test_full_pipeline_execution():
    bundle = _sample_bundle()

    with (
        patch(
            "app.services.hubspot_service.extract_deal_bundle",
            return_value=bundle,
        ),
        patch(
            "app.services.ai_enrichment.enrich_deal",
            side_effect=lambda b: b,
        ),
        patch(
            "app.services.shopify_service.resolve_or_create_customer",
            return_value="gid://shopify/Customer/555",
        ),
        patch(
            "app.services.airtable_service.validate_sku",
            return_value={
                "sku": "BB-1067521",
                "stock": 100,
                "catalog_price": 12.5,
                "title": "Burger Box Premium",
                "fields": {},
            },
        ),
        patch(
            "app.services.shopify_service.find_draft_order_by_deal",
            return_value=None,
        ),
        patch(
            "app.services.shopify_service.create_draft_order",
            return_value=ShopifyDraftOrderResult(
                draft_order_id="98765",
                name="#D1",
                total_price="118.75",
                customer_id="555",
                status="open",
            ),
        ),
        patch("app.workers.tasks.send_success_webhook", return_value=None),
        patch_workflow(),
    ):
        result = await _process_deal_async("9001", "trace-abc")

    assert result["deal_id"] == "9001"
    assert result["shopify_draft_order_id"] == "98765"
    assert result["total_amount"] == "118.75"
    assert result["customer_id"] == "555"
    assert result["line_item_count"] == 1


@pytest.mark.asyncio
async def test_pipeline_ai_enrichment_when_sku_missing():
    bundle = _sample_bundle(missing_sku=True)
    assert bundle.needs_enrichment() is True

    from app.services.ai_enrichment import enrich_deal

    enriched = await enrich_deal(bundle)
    assert enriched.line_items
    assert enriched.line_items[0].sku.upper().startswith("BB") or "1067521" in enriched.line_items[0].sku
    assert enriched.contact and enriched.contact.email == "buyer@acme.test"


@pytest.mark.asyncio
async def test_pipeline_out_of_stock_raises_and_alerts():
    from app.core.exceptions import CatalogValidationError

    bundle = _sample_bundle()

    with (
        patch("app.services.hubspot_service.extract_deal_bundle", return_value=bundle),
        patch("app.services.ai_enrichment.enrich_deal", side_effect=lambda b: b),
        patch(
            "app.services.shopify_service.resolve_or_create_customer",
            return_value="gid://shopify/Customer/1",
        ),
        patch(
            "app.services.airtable_service.validate_sku",
            side_effect=CatalogValidationError("SKU 'BB-1067521' out of stock", sku="BB-1067521"),
        ),
        patch("app.workers.tasks.send_alert_webhook") as mock_alert,
        patch_workflow(),
    ):
        with pytest.raises(CatalogValidationError):
            await _process_deal_async("9001", "trace-oos")
        mock_alert.assert_awaited()


# ---------------------------------------------------------------------------
# Service-level HTTP mocks with respx / httpx
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_shopify_customer_dedup_creates_when_missing():
    from app.config import get_settings
    from app.services import shopify_service

    settings = get_settings()
    gql = settings.shopify_graphql_url

    respx.post(gql).mock(
        side_effect=[
            Response(
                200,
                json={"data": {"customers": {"edges": []}}},
            ),
            Response(
                200,
                json={
                    "data": {
                        "customerCreate": {
                            "customer": {"id": "gid://shopify/Customer/42", "email": "a@b.co"},
                            "userErrors": [],
                        }
                    }
                },
            ),
        ]
    )

    cid = await shopify_service.resolve_or_create_customer(
        email="a@b.co", first_name="A", last_name="B"
    )
    assert cid == "gid://shopify/Customer/42"


@pytest.mark.asyncio
@respx.mock
async def test_airtable_validate_sku_ok():
    from app.config import get_settings
    from app.services import airtable_service

    settings = get_settings()
    url = (
        f"{settings.airtable_api_base.rstrip('/')}/"
        f"{settings.airtable_base_id}/{settings.airtable_table_name}"
    )
    respx.get(url).mock(
        return_value=Response(
            200,
            json={
                "records": [
                    {
                        "id": "rec1",
                        "fields": {"Code": "BB-1067521", "Stock": 50, "Price": 12.5, "Name": "Box"},
                    }
                ]
            },
        )
    )

    result = await airtable_service.validate_sku("BB-1067521", requested_qty=2)
    assert result["stock"] == 50
    assert result["catalog_price"] == 12.5


@pytest.mark.asyncio
@respx.mock
async def test_airtable_missing_sku_raises():
    from app.config import get_settings
    from app.core.exceptions import CatalogValidationError
    from app.services import airtable_service

    settings = get_settings()
    url = (
        f"{settings.airtable_api_base.rstrip('/')}/"
        f"{settings.airtable_base_id}/{settings.airtable_table_name}"
    )
    respx.get(url).mock(return_value=Response(200, json={"records": []}))

    with pytest.raises(CatalogValidationError):
        await airtable_service.validate_sku("NOPE-999", requested_qty=1)


@pytest.mark.asyncio
@respx.mock
async def test_shopify_draft_order_create():
    from app.config import get_settings
    from app.schemas.shopify import (
        DraftOrderCustomer,
        DraftOrderLineItem,
        ShopifyDraftOrderInput,
    )
    from app.services import shopify_service

    settings = get_settings()
    gql = settings.shopify_graphql_url
    respx.post(gql).mock(
        return_value=Response(
            200,
            json={
                "data": {
                    "draftOrderCreate": {
                        "draftOrder": {
                            "id": "gid://shopify/DraftOrder/111",
                            "name": "#D111",
                            "status": "OPEN",
                            "totalPriceSet": {
                                "shopMoney": {"amount": "25.00", "currencyCode": "EUR"}
                            },
                            "customer": {"id": "gid://shopify/Customer/555"},
                        },
                        "userErrors": [],
                    }
                }
            },
        )
    )

    payload = ShopifyDraftOrderInput(
        line_items=[DraftOrderLineItem(title="Box", quantity=2, price="12.50", sku="BB-1")],
        customer=DraftOrderCustomer(id=555, email="a@b.co"),
        email="a@b.co",
        note="Test",
    )
    result = await shopify_service.create_draft_order(payload)
    assert result.draft_order_id == "gid://shopify/DraftOrder/111"
    assert result.total_price == "25.00"
    assert result.customer_id == "gid://shopify/Customer/555"
    sent = json.loads(respx.calls[0].request.content)
    gql_input = sent["variables"]["input"]
    assert gql_input["presentmentCurrencyCode"] == "EUR"
    assert gql_input["lineItems"][0]["originalUnitPriceWithCurrency"] == {
        "amount": "12.50",
        "currencyCode": "EUR",
    }
    assert "originalUnitPrice" not in gql_input["lineItems"][0]


@pytest.mark.asyncio
@respx.mock
async def test_hubspot_extract_deal_bundle():
    from app.config import get_settings
    from app.services import hubspot_service

    settings = get_settings()
    base = settings.hubspot_api_base.rstrip("/")

    respx.get(f"{base}/crm/objects/2026-09/deals/77").mock(
        return_value=Response(
            200,
            json={
                "id": "77",
                "properties": {
                    "dealname": "Test Deal",
                    "amount": "100",
                    "billing_address": "X",
                    "billing_city": "Y",
                    "billing_country_region": "NL",
                    "billing_postal_code": "1",
                    "delivery_address": "X",
                    "delivery_city": "Y",
                    "delivery_country": "NL",
                    "delivery_zip": "1",
                    "payment_condition": "Net 14",
                },
                "associations": {
                    "companies": {"results": [{"id": "9", "type": "deal_to_company"}]},
                    "contacts": {"results": [{"id": "8", "type": "deal_to_contact"}]},
                    "line_items": {"results": [{"id": "7", "type": "deal_to_line_item"}]},
                },
            },
        )
    )
    respx.get(f"{base}/crm/objects/2026-09/companies/9").mock(
        return_value=Response(
            200,
            json={
                "id": "9",
                "properties": {
                    "name": "Acme",
                    "address": "1 St",
                    "city": "AMS",
                    "country": "NL",
                },
            },
        )
    )
    respx.get(f"{base}/crm/objects/2026-09/contacts/8").mock(
        return_value=Response(
            200,
            json={
                "id": "8",
                "properties": {
                    "email": "c@acme.test",
                    "firstname": "C",
                    "lastname": "D",
                    "phone": "",
                },
            },
        )
    )
    respx.post(f"{base}/crm/objects/2026-09/line_items/batch/read").mock(
        return_value=Response(
            200,
            json={
                "status": "COMPLETE",
                "results": [
                    {
                        "id": "7",
                        "properties": {
                            "hs_sku": "SKU-1",
                            "name": "Item",
                            "quantity": "3",
                            "price": "9.99",
                            "hs_discount_percentage": "0",
                        },
                    }
                ],
            },
        )
    )

    bundle = await hubspot_service.extract_deal_bundle("77")
    assert bundle.deal_id == "77"
    assert bundle.contact and bundle.contact.email == "c@acme.test"
    assert bundle.company and bundle.company.company_name == "Acme"
    assert len(bundle.line_items) == 1
    assert bundle.line_items[0].sku == "SKU-1"
    assert bundle.needs_enrichment() is False
