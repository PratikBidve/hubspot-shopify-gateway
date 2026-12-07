"""Shopify customer deduplication and draft order creation."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.clients.http import request_json
from app.config import get_settings
from app.core.exceptions import RetryableHTTPError, ShopifyAPIError
from app.core.idempotency import get_redis_client
from app.core.logging import get_logger
from app.schemas.shopify import ShopifyDraftOrderInput, ShopifyDraftOrderResult

logger = get_logger(__name__)


def _store_base_and_host() -> tuple[str, str]:
    settings = get_settings()
    base = settings.shopify_store_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = f"https://{base}"
    parsed = urlparse(base)
    host = parsed.netloc or base.removeprefix("https://").removeprefix("http://")
    return base, host


async def get_shopify_access_token(*, force_refresh: bool = False) -> str:
    """Return a valid Shopify Admin API access token.

    When ``shopify_client_id`` and ``shopify_client_secret`` are configured
    (mandatory Dec 2026 Client Credentials Grant), caches the short-lived token
    in Redis under ``shopify:oauth:token:{store_host}`` for
    ``max(60, int(expires_in) - 300)`` seconds and refreshes on cache miss or
    when ``force_refresh=True``. Falls back to ``shopify_access_token`` for
    legacy pre-Dec-2026 custom apps.
    """
    settings = get_settings()
    if not (settings.shopify_client_id and settings.shopify_client_secret):
        return settings.shopify_access_token

    base, store_host = _store_base_and_host()
    cache_key = f"shopify:oauth:token:{store_host}"

    if not force_refresh:
        try:
            r = get_redis_client()
            cached = r.get(cache_key)
            if cached:
                return str(cached)
        except Exception as exc:  # noqa: BLE001
            logger.warning("shopify_oauth_cache_read_failed", error=str(exc))

    token_url = f"{base}/admin/oauth/access_token"
    try:
        data = await request_json(
            "POST",
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": settings.shopify_client_id,
                "client_secret": settings.shopify_client_secret,
            },
            service="shopify",
        )
    except RetryableHTTPError:
        raise
    except Exception as exc:
        raise ShopifyAPIError(f"Shopify OAuth token exchange failed: {exc}") from exc

    access_token = data.get("access_token")
    if not access_token:
        raise ShopifyAPIError(f"Shopify OAuth response missing access_token: {data}")

    ttl = max(60, int(data.get("expires_in") or 3600) - 300)
    try:
        r = get_redis_client()
        r.setex(cache_key, ttl, access_token)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shopify_oauth_cache_write_failed", error=str(exc))

    logger.info("shopify_oauth_token_refreshed", store_host=store_host, ttl=ttl)
    return str(access_token)


def _headers(token: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Shopify-Access-Token": token,
    }


async def _graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = get_settings()
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables

    using_oauth = bool(settings.shopify_client_id and settings.shopify_client_secret)
    token = await get_shopify_access_token()

    for attempt in range(2):
        try:
            data = await request_json(
                "POST",
                settings.shopify_graphql_url,
                headers=_headers(token),
                json=payload,
                service="shopify",
            )
            break
        except RetryableHTTPError:
            raise
        except httpx.HTTPStatusError as exc:
            if using_oauth and attempt == 0 and exc.response.status_code == 401:
                logger.warning("shopify_oauth_401_refreshing")
                token = await get_shopify_access_token(force_refresh=True)
                continue
            raise ShopifyAPIError(str(exc)) from exc
        except Exception as exc:
            raise ShopifyAPIError(str(exc)) from exc

    if data.get("errors"):
        raise ShopifyAPIError(f"Shopify GraphQL errors: {data['errors']}")
    return data.get("data") or {}


def _edges(data: dict[str, Any], connection: str) -> list[dict[str, Any]]:
    """Return the ``edges`` list of a GraphQL connection, tolerating absences.

    Hides the ``data.get(connection) or {}).get("edges") or []`` walk so
    callers do not depend on GraphQL's nested envelope shape.
    """
    connection_node = data.get(connection) or {}
    return (connection_node.get("edges")) or []


async def find_customer_by_email(email: str) -> str | None:
    """
    Query Shopify Customer API by email.
    Returns Shopify customer GID/ID string if found, else None.
    """
    query = """
    query CustomersByEmail($query: String!) {
      customers(first: 5, query: $query) {
        edges {
          node {
            id
            email
          }
        }
      }
    }
    """
    data = await _graphql(query, {"query": f"email:{email}"})
    edges = _edges(data, "customers")
    if not edges:
        logger.info("shopify_customer_not_found", email=email)
        return None
    customer_id = edges[0]["node"]["id"]
    logger.info("shopify_customer_found", email=email, shopify_customer_id=customer_id)
    return customer_id


async def create_customer(
    *,
    email: str,
    first_name: str = "",
    last_name: str = "",
    phone: str = "",
) -> str:
    """Create a Shopify customer and return its GID."""
    mutation = """
    mutation customerCreate($input: CustomerInput!) {
      customerCreate(input: $input) {
        customer { id email }
        userErrors { field message }
      }
    }
    """
    variables = {
        "input": {
            "email": email,
            "firstName": first_name or None,
            "lastName": last_name or None,
            "phone": phone or None,
        }
    }
    # Strip Nones
    variables["input"] = {k: v for k, v in variables["input"].items() if v is not None}

    data = await _graphql(mutation, variables)
    result = data.get("customerCreate") or {}
    errors = result.get("userErrors") or []
    if errors:
        raise ShopifyAPIError(f"customerCreate userErrors: {errors}")
    customer = result.get("customer") or {}
    customer_id = customer.get("id")
    if not customer_id:
        raise ShopifyAPIError("customerCreate returned no customer id")
    logger.info("shopify_customer_created", email=email, shopify_customer_id=customer_id)
    return customer_id


async def resolve_or_create_customer(
    *,
    email: str,
    first_name: str = "",
    last_name: str = "",
    phone: str = "",
) -> str:
    """Deduplicate by email; create if missing."""
    existing = await find_customer_by_email(email)
    if existing:
        return existing
    return await create_customer(
        email=email,
        first_name=first_name,
        last_name=last_name,
        phone=phone,
    )


def _numeric_id(gid_or_id: str | int | None) -> int | None:
    if gid_or_id is None:
        return None
    s = str(gid_or_id)
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    try:
        return int(s)
    except ValueError:
        return None


def _deal_tag(deal_id: str) -> str:
    """Correlation tag stamped on every Shopify object for this deal."""
    return f"hubspot-deal:{deal_id}"


async def find_draft_order_by_deal(deal_id: str) -> ShopifyDraftOrderResult | None:
    """
    Reconcile against Shopify by the correlation tag ``hubspot-deal:{deal_id}``.

    Called BEFORE creating a draft order so that a previous attempt that
    succeeded (but whose acknowledgement was lost after a crash/timeout) is
    discovered instead of duplicated. The tag is the provider-backed
    idempotency field attached at creation time.
    """
    query = """
    query DraftOrdersByDeal($query: String!) {
      draftOrders(first: 5, query: $query) {
        edges {
          node {
            id
            name
            status
            totalPriceSet {
              shopMoney {
                amount
                currencyCode
              }
            }
            customer { id }
          }
        }
      }
    }
    """
    tag = _deal_tag(deal_id)
    try:
        data = await _graphql(query, {"query": f"tag:{tag}"})
    except RetryableHTTPError:
        raise
    except Exception as exc:  # noqa: BLE001
        # Non-retryable probe failure must not block creation — the create call
        # itself will surface real outages, while 429/5xx retries above.
        logger.warning("shopify_draft_order_reconcile_failed", deal_id=deal_id, error=str(exc))
        return None

    if data.get("errors"):
        logger.warning("shopify_draft_order_reconcile_errors", deal_id=deal_id, errors=data["errors"])
        return None

    edges = _edges(data, "draftOrders")
    for edge in edges:
        node = edge.get("node") or {}
        customer = node.get("customer") or {}
        total = ((node.get("totalPriceSet") or {}).get("shopMoney") or {}).get("amount")
        draft_id = node.get("id")
        if not draft_id:
            continue
        return ShopifyDraftOrderResult(
            draft_order_id=draft_id,
            name=node.get("name"),
            total_price=str(total) if total is not None else None,
            customer_id=str(customer.get("id")) if customer.get("id") else None,
            status=node.get("status"),
        )
    return None


async def reconcile_or_create_draft_order(
    deal_id: str,
    payload: ShopifyDraftOrderInput,
) -> tuple[ShopifyDraftOrderResult, bool]:
    """
    Create a draft order exactly once per deal.

    1. Reconcile: look up an existing draft order tagged ``hubspot-deal:{deal}``
       (created by a previous attempt that crashed before persisting success).
       If found, it is reused — at most one Draft Order per deal.
    2. Otherwise create a new one and persist its id in the workflow state.
    """
    existing = await find_draft_order_by_deal(deal_id)
    if existing is not None:
        logger.info(
            "shopify_draft_order_reused",
            deal_id=deal_id,
            shopify_draft_order_id=existing.draft_order_id,
        )
        return existing, True
    draft = await create_draft_order(payload)
    return draft, False


async def create_draft_order(payload: ShopifyDraftOrderInput) -> ShopifyDraftOrderResult:
    """
    Create a validated Draft Order via Shopify Admin GraphQL ``draftOrderCreate``.
    """
    settings = get_settings()
    mutation = """
    mutation draftOrderCreate($input: DraftOrderInput!) {
      draftOrderCreate(input: $input) {
        draftOrder {
          id
          name
          status
          totalPriceSet {
            shopMoney {
              amount
              currencyCode
            }
          }
          customer {
            id
          }
        }
        userErrors {
          field
          message
        }
      }
    }
    """
    gql_input = payload.to_graphql_input(default_currency=settings.shopify_default_currency)
    data = await _graphql(mutation, {"input": gql_input})

    create_node = data.get("draftOrderCreate") or {}
    user_errors = create_node.get("userErrors") or []
    if user_errors:
        raise ShopifyAPIError(f"draftOrderCreate userErrors: {user_errors}")

    draft = create_node.get("draftOrder") or {}
    draft_id = draft.get("id")
    if not draft_id:
        raise ShopifyAPIError(f"draftOrderCreate returned unexpected payload: {data}")

    customer = draft.get("customer") or {}
    total = ((draft.get("totalPriceSet") or {}).get("shopMoney") or {}).get("amount")
    result = ShopifyDraftOrderResult(
        draft_order_id=str(draft_id),
        name=draft.get("name"),
        total_price=str(total) if total is not None else None,
        customer_id=str(customer.get("id")) if customer.get("id") is not None else None,
        status=draft.get("status"),
    )
    logger.info(
        "shopify_draft_order_created",
        shopify_draft_order_id=result.draft_order_id,
        total_amount=result.total_price,
        customer_id=result.customer_id,
    )
    return result


def build_draft_order_input(
    *,
    deal_id: str,
    customer_id: str,
    email: str,
    note: str,
    line_items: list[dict[str, Any]],
    company_id: str = "",
    shipping: dict[str, str] | None = None,
    billing: dict[str, str] | None = None,
    discount_percentage: float = 0.0,
    currency_code: str | None = None,
) -> ShopifyDraftOrderInput:
    """Construct a validated ShopifyDraftOrderInput from pipeline data."""
    from app.schemas.shopify import (
        DraftOrderAddress,
        DraftOrderAppliedDiscount,
        DraftOrderCustomer,
        DraftOrderLineItem,
    )

    items = [
        DraftOrderLineItem(
            title=item.get("title") or item.get("sku") or "Item",
            quantity=int(item["quantity"]),
            price=str(item.get("price") if item.get("price") is not None else "0.00"),
            sku=item.get("sku"),
        )
        for item in line_items
    ]

    applied = None
    if discount_percentage and discount_percentage > 0:
        applied = DraftOrderAppliedDiscount(value=str(discount_percentage))

    tags = [f"hubspot-deal:{deal_id}"]
    if company_id:
        tags.append(f"HubspotCompanyId-{company_id}")

    return ShopifyDraftOrderInput(
        line_items=items,
        customer=DraftOrderCustomer(id=customer_id, email=email),
        email=email,
        note=note,
        tags=tags,
        tax_exempt=True,
        presentment_currency_code=currency_code,
        shipping_address=DraftOrderAddress(**(shipping or {})),
        billing_address=DraftOrderAddress(**(billing or {})),
        applied_discount=applied,
    )
