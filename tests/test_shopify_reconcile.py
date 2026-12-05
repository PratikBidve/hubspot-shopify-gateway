"""Shopify outbound idempotency — reconciliation by deal tag."""

from __future__ import annotations

import pytest
import respx
from httpx import Response

from app.config import get_settings
from app.schemas.shopify import (
    DraftOrderCustomer,
    DraftOrderLineItem,
    ShopifyDraftOrderInput,
)
from app.services import shopify_service


def _draft_input() -> ShopifyDraftOrderInput:
    return ShopifyDraftOrderInput(
        line_items=[DraftOrderLineItem(title="Box", quantity=2, price="12.50", sku="BB-1")],
        customer=DraftOrderCustomer(id=555, email="a@b.co"),
        email="a@b.co",
        note="Test",
        tags="hubspot-deal:1001",
    )


def test_build_draft_order_input_stamps_deal_tag():
    from app.config import get_settings

    settings = get_settings()
    payload = shopify_service.build_draft_order_input(
        deal_id="1001",
        customer_id="555",
        email="a@b.co",
        note="n",
        line_items=[{"title": "Box", "quantity": 1, "price": "1.00", "sku": "BB-1"}],
    )
    assert "hubspot-deal:1001" in payload.tags


@pytest.mark.asyncio
@respx.mock
async def test_reconcile_reuses_existing_draft_order():
    settings = get_settings()
    gql = settings.shopify_graphql_url

    respx.post(gql).mock(
        return_value=Response(
            200,
            json={
                "data": {
                    "draftOrders": {
                        "edges": [
                            {
                                "node": {
                                    "id": "gid://shopify/DraftOrder/999",
                                    "name": "#D999",
                                    "status": "open",
                                    "totalPriceSet": {
                                        "shopMoney": {"amount": "25.00", "currencyCode": "EUR"}
                                    },
                                    "customer": {"id": "gid://shopify/Customer/555"},
                                }
                            }
                        ]
                    }
                }
            },
        )
    )

    result, reused = await shopify_service.reconcile_or_create_draft_order("1001", _draft_input())
    assert reused is True
    assert result.draft_order_id == "gid://shopify/DraftOrder/999"
    assert result.total_price == "25.00"
    # The REST create endpoint must NOT have been called.
    assert not respx.calls or all("draft_orders.json" not in c.request.url.path for c in respx.calls)


@pytest.mark.asyncio
@respx.mock
async def test_reconcile_creates_when_no_existing():
    settings = get_settings()
    gql = settings.shopify_graphql_url

    respx.post(gql).mock(
        side_effect=[
            Response(200, json={"data": {"draftOrders": {"edges": []}}}),
            Response(
                200,
                json={
                    "data": {
                        "draftOrderCreate": {
                            "draftOrder": {
                                "id": "gid://shopify/DraftOrder/321",
                                "name": "#D321",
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
            ),
        ]
    )

    result, reused = await shopify_service.reconcile_or_create_draft_order("1001", _draft_input())
    assert reused is False
    assert result.draft_order_id == "gid://shopify/DraftOrder/321"


@pytest.mark.asyncio
@respx.mock
async def test_reconcile_never_creates_duplicate_after_timeout():
    """Crash-after-create scenario: the tag search finds the draft that a
    previous attempt created before it could record success."""
    settings = get_settings()
    gql = settings.shopify_graphql_url

    respx.post(gql).mock(
        return_value=Response(
            200,
            json={
                "data": {
                    "draftOrders": {
                        "edges": [
                            {
                                "node": {
                                    "id": "gid://shopify/DraftOrder/777",
                                    "name": "#D777",
                                    "status": "open",
                                    "totalPriceSet": {
                                        "shopMoney": {"amount": "10.00", "currencyCode": "EUR"}
                                    },
                                }
                            }
                        ]
                    }
                }
            },
        )
    )

    result, reused = await shopify_service.reconcile_or_create_draft_order("1001", _draft_input())
    assert reused is True
    assert result.draft_order_id == "gid://shopify/DraftOrder/777"
    assert all("draft_orders.json" not in c.request.url.path for c in respx.calls)