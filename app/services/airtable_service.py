"""Airtable catalog validation — stock levels and pricing rules."""

from __future__ import annotations

from typing import Any

from app.clients.http import request_json
from app.config import get_settings
from app.core.exceptions import (
    AirtableAPIError,
    CatalogValidationError,
    RetryableHTTPError,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


def _headers() -> dict[str, str]:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.airtable_api_key}",
        "Content-Type": "application/json",
    }


def _table_url() -> str:
    settings = get_settings()
    return (
        f"{settings.airtable_api_base.rstrip('/')}/"
        f"{settings.airtable_base_id}/{settings.airtable_table_name}"
    )


async def query_sku(sku: str) -> dict[str, Any] | None:
    """
    Query Airtable inventory table by SKU / Code field.
    Returns the first matching record fields dict, or None if missing.
    """
    # Escape backslashes before single quotes in formula
    safe_sku = sku.replace("\\", "\\\\").replace("'", "\\'")
    formula = f"OR({{Code}}='{safe_sku}', {{SKU}}='{safe_sku}')"
    try:
        data = await request_json(
            "GET",
            _table_url(),
            headers=_headers(),
            params={"filterByFormula": formula, "maxRecords": 1},
            service="airtable",
        )
    except RetryableHTTPError:
        raise
    except Exception as exc:
        raise AirtableAPIError(str(exc)) from exc

    records = data.get("records") or []
    if not records:
        logger.warning("airtable_sku_missing", sku=sku)
        return None
    fields = records[0].get("fields") or {}
    logger.info("airtable_sku_found", sku=sku, record_id=records[0].get("id"))
    return fields


# Field-name alternatives per catalog concept. Airtable bases differ in
# column naming, so each concept carries a tuple of acceptable keys tried
# in order. One map + one numeric extractor replaces the two near-identical
# switch loops that previously lived here.
CATALOG_FIELDS: dict[str, tuple[str, ...]] = {
    "stock": ("Stock", "stock", "Quantity Available", "qty", "Qty", "Inventory"),
    "price": ("Price", "price", "Unit Price", "unit_price"),
    "title": ("Name", "Title", "name"),
}


def _first_numeric_field(
    fields: dict[str, Any],
    keys: tuple[str, ...],
    *,
    coerce=int,
    default: float | None = None,
) -> float | int | None:
    """First numeric value found under any of ``keys`` in ``fields``.

    Returns ``default`` when no key is present or none parses. ``coerce``
    is ``int`` for stock (truncated) or ``float`` for price; both skip
    non-numeric values rather than raising.
    """
    for key in keys:
        value = fields.get(key)
        if value is None:
            continue
        try:
            return coerce(float(value))
        except (TypeError, ValueError):
            continue
    return default


def _stock_level(fields: dict[str, Any]) -> int:
    # If no stock field is present, treat as available (legacy catalogs).
    level = _first_numeric_field(fields, CATALOG_FIELDS["stock"], coerce=int, default=None)
    return int(level) if level is not None else 999999


def _catalog_price(fields: dict[str, Any]) -> float | None:
    return _first_numeric_field(fields, CATALOG_FIELDS["price"], coerce=float, default=None)  # type: ignore[return-value]


async def validate_sku(
    sku: str,
    *,
    requested_qty: int = 1,
    deal_price: float | None = None,
) -> dict[str, Any]:
    """
    Validate live stock levels and pricing rules for a SKU.

    Returns enriched catalog metadata on success.
    Raises CatalogValidationError if SKU is missing or out of stock.
    """
    fields = await query_sku(sku)
    if fields is None:
        raise CatalogValidationError(f"SKU '{sku}' not found in Airtable catalog", sku=sku)

    stock = _stock_level(fields)
    if stock < requested_qty:
        raise CatalogValidationError(
            f"SKU '{sku}' out of stock (available={stock}, requested={requested_qty})",
            sku=sku,
        )

    catalog_price = _catalog_price(fields)
    # Soft pricing rule: warn via log if deal price diverges > 50% from catalog
    if catalog_price is not None and deal_price is not None and catalog_price > 0:
        delta = abs(deal_price - catalog_price) / catalog_price
        if delta > 0.5:
            logger.warning(
                "pricing_rule_divergence",
                sku=sku,
                deal_price=deal_price,
                catalog_price=catalog_price,
                delta_pct=round(delta * 100, 2),
            )

    result = {
        "sku": sku,
        "stock": stock,
        "catalog_price": catalog_price,
        "title": next((fields[k] for k in CATALOG_FIELDS["title"] if fields.get(k)), None) or sku,
        "fields": fields,
    }
    logger.info(
        "airtable_sku_validated",
        sku=sku,
        stock=stock,
        catalog_price=catalog_price,
        requested_qty=requested_qty,
    )
    return result
