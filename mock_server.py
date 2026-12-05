"""Mock API server simulating HubSpot, Shopify, and Airtable for demo mode.

Run with: uvicorn mock_server:app --host 0.0.0.0 --port 9000
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="TBC Mock API Server", version="1.0.0")

# ---------------------------------------------------------------------------
# Realistic demo data
# ---------------------------------------------------------------------------

DEMO_DEALS: dict[str, dict[str, Any]] = {
    "__default__": {
        "id": "999001",
        "properties": {
            "dealname": "Acme Burger Box Order — Q3 Restock",
            "amount": "237.50",
            "billing_address": "Keizersgracht 123",
            "billing_city": "Amsterdam",
            "billing_postal_code": "1015CJ",
            "billing_country_region": "Netherlands",
            "delivery_address": "Prinsengracht 456",
            "delivery_city": "Amsterdam",
            "delivery_country": "Netherlands",
            "delivery_zip": "1017KL",
            "payment_condition": "Net 30",
            "discount_percentage": "5",
        },
    },
}

DEMO_COMPANIES: dict[str, dict[str, Any]] = {
    "5001": {
        "id": "5001",
        "properties": {
            "name": "Acme Corp B.V.",
            "address": "Keizersgracht 123",
            "city": "Amsterdam",
            "country": "Netherlands",
        },
    },
}

DEMO_CONTACTS: dict[str, dict[str, Any]] = {
    "6001": {
        "id": "6001",
        "properties": {
            "email": "ada.buyer@acme.test",
            "firstname": "Ada",
            "lastname": "Buyer",
            "phone": "+31-20-555-0142",
        },
    },
}

DEMO_LINE_ITEMS: dict[str, dict[str, Any]] = {
    "7001": {
        "id": "7001",
        "properties": {
            "hs_sku": "BB-1067521",
            "name": "Burger Box Premium (12-pack)",
            "quantity": "10",
            "price": "12.50",
            "hs_discount_percentage": "5",
            "description": "Premium sustainable burger packaging — 12-pack",
        },
    },
    "7002": {
        "id": "7002",
        "properties": {
            "hs_sku": "BB-2034890",
            "name": "Fries Sleeve Kraft (50-pack)",
            "quantity": "15",
            "price": "8.75",
            "hs_discount_percentage": "0",
            "description": "Kraft paper fries sleeve — 50-pack",
        },
    },
}

DEMO_AIRTABLE_INVENTORY: dict[str, dict[str, Any]] = {
    "BB-1067521": {
        "id": "rec_bb1067521",
        "fields": {
            "Code": "BB-1067521",
            "SKU": "BB-1067521",
            "Name": "Burger Box Premium (12-pack)",
            "Stock": 150,
            "Price": 12.50,
            "Category": "Packaging",
            "Status": "Active",
        },
    },
    "BB-2034890": {
        "id": "rec_bb2034890",
        "fields": {
            "Code": "BB-2034890",
            "SKU": "BB-2034890",
            "Name": "Fries Sleeve Kraft (50-pack)",
            "Stock": 200,
            "Price": 8.75,
            "Category": "Packaging",
            "Status": "Active",
        },
    },
}

# Track created draft orders for realism
_draft_order_counter = 2000


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    return {"status": "ok", "service": "TBC Mock API Server"}


# ---------------------------------------------------------------------------
# HubSpot Mock Endpoints
# ---------------------------------------------------------------------------


@app.get("/crm/objects/{version}/deals/{deal_id}")
@app.get("/crm/v3/objects/deals/{deal_id}")
async def get_deal(deal_id: str, version: str = "2026-09", associations: str | None = None):
    deal = DEMO_DEALS.get(deal_id, DEMO_DEALS["__default__"]).copy()
    deal["id"] = deal_id
    if associations:
        requested = {a.strip() for a in associations.split(",") if a.strip()}
        assoc_map: dict[str, Any] = {}
        if "companies" in requested:
            assoc_map["companies"] = {
                "results": [{"id": "5001", "type": "deal_to_company"}]
            }
        if "contacts" in requested:
            assoc_map["contacts"] = {
                "results": [{"id": "6001", "type": "deal_to_contact"}]
            }
        if "line_items" in requested:
            assoc_map["line_items"] = {
                "results": [
                    {"id": "7001", "type": "deal_to_line_item"},
                    {"id": "7002", "type": "deal_to_line_item"},
                ]
            }
        deal["associations"] = assoc_map
    return deal


@app.get("/crm/objects/{version}/deals/{deal_id}/associations/{object_type}")
@app.get("/crm/v4/objects/deals/{deal_id}/associations/{object_type}")
async def get_deal_associations(deal_id: str, object_type: str, version: str = "2026-09"):
    if object_type == "companies":
        return {
            "results": [
                {
                    "toObjectId": 5001,
                    "associationTypes": [{"typeId": 5, "label": "Primary"}],
                }
            ]
        }
    elif object_type == "contacts":
        return {"results": [{"toObjectId": 6001}]}
    elif object_type == "line_items":
        return {
            "results": [
                {"toObjectId": 7001},
                {"toObjectId": 7002},
            ]
        }
    return {"results": []}


@app.get("/crm/objects/{version}/companies/{company_id}")
@app.get("/crm/v3/objects/companies/{company_id}")
async def get_company(company_id: str, version: str = "2026-09"):
    return DEMO_COMPANIES.get(company_id, DEMO_COMPANIES["5001"])


@app.get("/crm/objects/{version}/contacts/{contact_id}")
@app.get("/crm/v3/objects/contacts/{contact_id}")
async def get_contact(contact_id: str, version: str = "2026-09"):
    return DEMO_CONTACTS.get(contact_id, DEMO_CONTACTS["6001"])


@app.get("/crm/objects/{version}/line_items/{item_id}")
@app.get("/crm/v3/objects/line_items/{item_id}")
async def get_line_item(item_id: str, version: str = "2026-09"):
    return DEMO_LINE_ITEMS.get(item_id, DEMO_LINE_ITEMS["7001"])


@app.post("/crm/objects/{version}/line_items/batch/read")
@app.post("/crm/v3/objects/line_items/batch/read")
async def batch_read_line_items(request: Request, version: str = "2026-09"):
    body = await request.json()
    inputs = body.get("inputs") or []
    results = [
        DEMO_LINE_ITEMS.get(str(inp.get("id")), DEMO_LINE_ITEMS["7001"])
        for inp in inputs
    ]
    return {"status": "COMPLETE", "results": results}


# ---------------------------------------------------------------------------
# HubSpot Integration endpoint (for health check)
# ---------------------------------------------------------------------------


@app.get("/integrations/v1/me")
async def hubspot_me():
    return {"portalId": 12345678, "appId": 99999}


# ---------------------------------------------------------------------------
# Shopify Mock Endpoints
# ---------------------------------------------------------------------------


@app.post("/admin/oauth/access_token")
async def shopify_oauth_token(request: Request):
    form = await request.form()
    if form.get("grant_type") != "client_credentials" or not form.get("client_id"):
        return JSONResponse(status_code=400, content={"error": "invalid_request"})
    return {
        "access_token": "demo-shopify-oauth-token",
        "expires_in": 86399,
    }


@app.post("/admin/api/{version}/graphql.json")
async def shopify_graphql(version: str, request: Request):
    global _draft_order_counter
    body = await request.json()
    query = body.get("query", "")
    variables = body.get("variables") or {}

    # Health probe
    if "shop" in query and "id" in query and "draftOrder" not in query:
        return {"data": {"shop": {"id": "gid://shopify/Shop/1"}}}

    # Draft order reconciliation lookup
    if "DraftOrdersByDeal" in query or "draftOrders(" in query:
        return {"data": {"draftOrders": {"edges": []}}}

    # Draft order creation (2026-10 pure GraphQL)
    if "draftOrderCreate" in query:
        _draft_order_counter += 1
        order_id = _draft_order_counter
        draft_input = variables.get("input") or {}
        currency = draft_input.get("presentmentCurrencyCode") or "EUR"
        total = 0.0
        for item in draft_input.get("lineItems") or []:
            price_obj = item.get("originalUnitPriceWithCurrency") or {}
            price = float(price_obj.get("amount") or item.get("originalUnitPrice") or 0)
            qty = int(item.get("quantity", 1))
            total += price * qty
        discount = draft_input.get("appliedDiscount") or {}
        if discount:
            pct = float(discount.get("value") or 0)
            total = total * (1 - pct / 100)
        customer_gid = (draft_input.get("purchasingEntity") or {}).get(
            "customerId"
        ) or "gid://shopify/Customer/7001"
        return {
            "data": {
                "draftOrderCreate": {
                    "draftOrder": {
                        "id": f"gid://shopify/DraftOrder/{order_id}",
                        "name": f"#D-{order_id}",
                        "status": "OPEN",
                        "totalPriceSet": {
                            "shopMoney": {
                                "amount": f"{total:.2f}",
                                "currencyCode": currency,
                            }
                        },
                        "customer": {"id": customer_gid},
                    },
                    "userErrors": [],
                }
            }
        }

    # Customer lookup by email
    if "CustomersByEmail" in query or "customers(" in query:
        return {
            "data": {
                "customers": {
                    "edges": [
                        {
                            "node": {
                                "id": "gid://shopify/Customer/7001",
                                "email": "ada.buyer@acme.test",
                            }
                        }
                    ]
                }
            }
        }

    # Customer create
    if "customerCreate" in query:
        return {
            "data": {
                "customerCreate": {
                    "customer": {
                        "id": "gid://shopify/Customer/7001",
                        "email": "ada.buyer@acme.test",
                    },
                    "userErrors": [],
                }
            }
        }

    return {"data": {}}


@app.post("/admin/api/{version}/draft_orders.json")
async def shopify_create_draft_order(version: str, request: Request):
    global _draft_order_counter
    _draft_order_counter += 1
    order_id = _draft_order_counter

    body = await request.json()
    draft_input = body.get("draft_order", {})

    # Calculate total from line items
    total = 0.0
    line_items = draft_input.get("line_items", [])
    for item in line_items:
        price = float(item.get("price", 0))
        qty = int(item.get("quantity", 1))
        total += price * qty

    # Apply discount if present
    discount = draft_input.get("applied_discount")
    if discount:
        pct = float(discount.get("value", 0))
        total = total * (1 - pct / 100)

    return JSONResponse(
        status_code=201,
        content={
            "draft_order": {
                "id": order_id,
                "name": f"#D-{order_id}",
                "total_price": f"{total:.2f}",
                "status": "open",
                "customer": {
                    "id": 7001,
                    "email": "ada.buyer@acme.test",
                },
                "line_items": line_items,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "currency": "EUR",
                "tax_exempt": draft_input.get("tax_exempt", True),
            }
        },
    )


# ---------------------------------------------------------------------------
# Airtable Mock Endpoints
# ---------------------------------------------------------------------------


@app.get("/v0/{base_id}/{table_name}")
async def airtable_list_records(
    base_id: str,
    table_name: str,
    filterByFormula: str | None = None,
    maxRecords: int | None = None,
):
    # Extract SKU from filter formula: OR({Code}='BB-1067521', {SKU}='BB-1067521')
    records = []
    if filterByFormula:
        for sku, record in DEMO_AIRTABLE_INVENTORY.items():
            if sku in filterByFormula:
                records.append(record)
                break

    return {"records": records}


# ---------------------------------------------------------------------------
# Webhook receivers (success / error / alert)
# ---------------------------------------------------------------------------


@app.post("/webhook/{kind}")
async def receive_webhook(kind: str, request: Request):
    body = await request.json()
    print(f"[MOCK] Received {kind} webhook: {body}")
    return {"status": "received", "kind": kind}
