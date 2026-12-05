"""Async HubSpot CRM extraction service."""

from __future__ import annotations

import asyncio
from typing import Any

from app.clients.http import request_json
from app.config import get_settings
from app.core.exceptions import HubSpotAPIError, RetryableHTTPError
from app.core.logging import get_logger
from app.schemas.hubspot import CompanyInfo, ContactInfo, DealBundle, LineItem

logger = get_logger(__name__)

DEAL_PROPERTIES = [
    "dealname",
    "amount",
    "billing_address",
    "billing_city",
    "billing_postal_code",
    "billing_country_region",
    "delivery_address",
    "delivery_city",
    "delivery_country",
    "delivery_zip",
    "payment_condition",
    "discount_percentage",
    "deal_currency_code",
]

LINE_ITEM_PROPERTIES = [
    "hs_sku",
    "name",
    "quantity",
    "price",
    "hs_discount_percentage",
    "description",
]

CONTACT_PROPERTIES = ["email", "firstname", "lastname", "phone"]
COMPANY_PROPERTIES = ["name", "address", "city", "country"]


def _headers() -> dict[str, str]:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.hubspot_access_token}",
        "Content-Type": "application/json",
    }


def _base() -> str:
    return get_settings().hubspot_api_base.rstrip("/")


def _crm_path(resource: str, *, legacy_version: str = "v3") -> str:
    """Build HubSpot CRM path, supporting 2026-09 date-based and legacy v3/v4 overrides."""
    version = (get_settings().hubspot_api_version or "2026-09").strip()
    if version in {"v3", "v4"}:
        return f"/crm/{legacy_version}/{resource}"
    return f"/crm/objects/{version}/{resource}"


async def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json: Any = None,
) -> dict[str, Any]:
    try:
        return await request_json(
            method,
            f"{_base()}{path}",
            headers=_headers(),
            params=params,
            json=json,
            service="hubspot",
        )
    except (HubSpotAPIError, RetryableHTTPError):
        raise
    except Exception as exc:
        raise HubSpotAPIError(str(exc)) from exc


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return await _request("GET", path, params=params)


async def fetch_deal(deal_id: str) -> dict[str, Any]:
    return await _get(
        _crm_path(f"deals/{deal_id}"),
        params={
            "properties": ",".join(DEAL_PROPERTIES),
            "associations": "companies,contacts,line_items",
        },
    )


async def fetch_deal_associations(deal_id: str, object_type: str) -> list[dict[str, Any]]:
    data = await _get(
        _crm_path(f"deals/{deal_id}/associations/{object_type}", legacy_version="v4")
    )
    return data.get("results", [])


async def fetch_contact(contact_id: str) -> dict[str, Any]:
    return await _get(
        _crm_path(f"contacts/{contact_id}"),
        params={"properties": ",".join(CONTACT_PROPERTIES)},
    )


async def fetch_company(company_id: str) -> dict[str, Any]:
    return await _get(
        _crm_path(f"companies/{company_id}"),
        params={"properties": ",".join(COMPANY_PROPERTIES)},
    )


async def fetch_line_item(line_item_id: str) -> dict[str, Any]:
    return await _get(
        _crm_path(f"line_items/{line_item_id}"),
        params={"properties": ",".join(LINE_ITEM_PROPERTIES)},
    )


async def fetch_line_items_batch(line_item_ids: list[str]) -> list[dict[str, Any]]:
    """Batch-read line items in chunks of 100 to eliminate N+1 sequential calls."""
    if not line_item_ids:
        return []
    results: list[dict[str, Any]] = []
    path = _crm_path("line_items/batch/read")
    for i in range(0, len(line_item_ids), 100):
        chunk = line_item_ids[i : i + 100]
        data = await _request(
            "POST",
            path,
            json={
                "inputs": [{"id": str(lid)} for lid in chunk],
                "properties": LINE_ITEM_PROPERTIES,
            },
        )
        results.extend(data.get("results") or [])
    return results


def _association_target(assoc: dict[str, Any]) -> str | None:
    """The HubSpot object id this association points at.

    HubSpot returns the target under any of ``toObjectId`` (v4),
    ``to_object_id`` (snake-cased variants), or a bare ``id``. This one
    helper is the single place that knows the three parallel shapes, so
    callers no longer repeat the ``or`` cascade per association type.
    """
    return (
        assoc.get("toObjectId")
        or assoc.get("to_object_id")
        or assoc.get("id")
    )


def _pick_primary_company(associations: list[dict[str, Any]]) -> str | None:
    """Prefer v4 ``typeId == 5`` or 2026-09 inline ``deal_to_company``, else first result."""
    for assoc in associations:
        if assoc.get("type") == "deal_to_company":
            target = _association_target(assoc)
            if target is not None:
                return str(target)
        types = assoc.get("associationTypes") or assoc.get("association_types") or []
        for t in types:
            type_id = t.get("typeId") if "typeId" in t else t.get("type_id")
            if type_id == 5 or t.get("type") == "deal_to_company":
                target = _association_target(assoc)
                return str(target) if target is not None else None
    if associations:
        target = _association_target(associations[0])
        return str(target) if target is not None else None
    return None


def _parse_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_int(value: Any, default: int = 1) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


async def extract_deal_bundle(deal_id: str) -> DealBundle:
    """
    Fetch Deal + Company + Contact + Line Items and return a structured DealBundle.
    """
    logger.info("hubspot_extract_start", deal_id=deal_id)

    deal = await fetch_deal(deal_id)
    props = deal.get("properties") or {}

    # Prefer inline associations from the 2026-09 deal fetch; fall back to parallel calls
    inline_assocs = deal.get("associations") or {}
    if any(k in inline_assocs for k in ("companies", "contacts", "line_items")):
        company_assocs = (inline_assocs.get("companies") or {}).get("results", [])
        contact_assocs = (inline_assocs.get("contacts") or {}).get("results", [])
        line_item_assocs = (inline_assocs.get("line_items") or {}).get("results", [])
    else:
        company_assocs, contact_assocs, line_item_assocs = await asyncio.gather(
            fetch_deal_associations(deal_id, "companies"),
            fetch_deal_associations(deal_id, "contacts"),
            fetch_deal_associations(deal_id, "line_items"),
        )

    company_id = _pick_primary_company(company_assocs)
    contact_id: str | None = None
    if contact_assocs:
        target = _association_target(contact_assocs[0])
        if target is not None:
            contact_id = str(target)

    line_item_ids: list[str] = []
    for assoc in line_item_assocs:
        target = _association_target(assoc)
        if target is not None:
            line_item_ids.append(str(target))

    async def _noop() -> None:
        return None

    company_raw, contact_raw, raw_line_items = await asyncio.gather(
        fetch_company(company_id) if company_id else _noop(),
        fetch_contact(contact_id) if contact_id else _noop(),
        fetch_line_items_batch(line_item_ids),
    )

    company_info: CompanyInfo | None = None
    if company_raw and company_id:
        cprops = company_raw.get("properties") or {}
        company_info = CompanyInfo(
            company_id=str(company_raw.get("id", company_id)),
            company_name=cprops.get("name") or "",
            company_address=cprops.get("address") or "",
            company_city=cprops.get("city") or "",
            company_country=cprops.get("country") or "",
        )

    contact_info: ContactInfo | None = None
    if contact_raw and contact_id:
        ctprops = contact_raw.get("properties") or {}
        contact_info = ContactInfo(
            email=ctprops.get("email") or "",
            first_name=ctprops.get("firstname") or "",
            last_name=ctprops.get("lastname") or "",
            phone=ctprops.get("phone") or "",
            contact_id=str(contact_raw.get("id", contact_id)),
        )

    line_items: list[LineItem] = []
    for item in raw_line_items:
        lid = str(item.get("id") or "")
        iprops = item.get("properties") or {}
        line_items.append(
            LineItem(
                sku=str(iprops.get("hs_sku") or "").strip(),
                quantity=_parse_int(iprops.get("quantity"), default=1),
                title=iprops.get("name") or iprops.get("description"),
                price=_parse_float(iprops.get("price")),
                discount_percentage=_parse_float(iprops.get("hs_discount_percentage")) or 0.0,
                hubspot_line_item_id=lid or None,
            )
        )

    raw_currency = (props.get("deal_currency_code") or "").strip().upper() or None
    bundle = DealBundle(
        deal_id=str(deal_id),
        deal_name=props.get("dealname") or "",
        amount=_parse_float(props.get("amount")),
        billing_address=props.get("billing_address") or "",
        billing_city=props.get("billing_city") or "",
        billing_country=props.get("billing_country_region") or "",
        billing_postal_code=props.get("billing_postal_code") or "",
        delivery_address=props.get("delivery_address") or "",
        delivery_city=props.get("delivery_city") or "",
        delivery_country=props.get("delivery_country") or "",
        delivery_zip=props.get("delivery_zip") or "",
        payment_condition=props.get("payment_condition") or "",
        discount_percentage=_parse_float(props.get("discount_percentage")) or 0.0,
        currency_code=raw_currency,
        company=company_info,
        contact=contact_info,
        line_items=line_items,
        raw_payload={
            "deal": deal,
            "company_associations": company_assocs,
            "contact_associations": contact_assocs,
            "line_items": raw_line_items,
        },
    )

    logger.info(
        "hubspot_extract_complete",
        deal_id=deal_id,
        line_item_count=len(line_items),
        has_contact=bool(contact_info and contact_info.email),
        has_company=bool(company_info),
    )
    return bundle
