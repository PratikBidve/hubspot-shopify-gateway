"""Pydantic schemas for Shopify Draft Order payloads."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DraftOrderLineItem(BaseModel):
    title: str
    quantity: int = Field(ge=1)
    price: str
    sku: str | None = None
    taxable: bool = False


class DraftOrderAddress(BaseModel):
    address1: str = ""
    city: str = ""
    province: str = ""
    country: str = ""
    zip: str = ""
    company: str | None = None
    first_name: str | None = None
    last_name: str | None = None


class DraftOrderCustomer(BaseModel):
    id: str | int | None = None
    email: str | None = None


class DraftOrderAppliedDiscount(BaseModel):
    description: str = "Order Discount"
    value_type: str = "percentage"
    value: str = "0"
    title: str = "Order Discount"


class ShopifyDraftOrderInput(BaseModel):
    """Validated Shopify Draft Order REST/GraphQL input."""

    line_items: list[DraftOrderLineItem]
    customer: DraftOrderCustomer | None = None
    email: str | None = None
    note: str | None = None
    tags: list[str] | str | None = None
    tax_exempt: bool = True
    presentment_currency_code: str | None = None
    shipping_address: DraftOrderAddress | None = None
    billing_address: DraftOrderAddress | None = None
    applied_discount: DraftOrderAppliedDiscount | None = None
    use_customer_default_address: bool = False

    def to_rest_payload(self) -> dict:
        """Serialize to Shopify Admin REST ``draft_order`` envelope."""
        draft: dict = {
            "line_items": [item.model_dump(exclude_none=True) for item in self.line_items],
            "tax_exempt": self.tax_exempt,
        }
        if self.email:
            draft["email"] = str(self.email)
        if self.note:
            draft["note"] = self.note
        if self.tags:
            draft["tags"] = self.tags
        if self.customer and self.customer.id:
            draft["customer"] = {"id": self.customer.id}
        if self.shipping_address:
            draft["shipping_address"] = self.shipping_address.model_dump(exclude_none=True)
        if self.billing_address:
            draft["billing_address"] = self.billing_address.model_dump(exclude_none=True)
        if self.applied_discount and float(self.applied_discount.value or 0) > 0:
            draft["applied_discount"] = {
                "description": self.applied_discount.description,
                "value_type": self.applied_discount.value_type,
                "value": self.applied_discount.value,
                "title": self.applied_discount.title,
            }
        return {"draft_order": draft}

    def to_graphql_input(self, *, default_currency: str = "EUR") -> dict:
        """Serialize to Shopify 2026-10 GraphQL ``DraftOrderInput``."""
        currency = (self.presentment_currency_code or default_currency or "EUR").upper()

        def _format_address(addr: DraftOrderAddress) -> dict:
            mapped = {
                "address1": addr.address1 or None,
                "city": addr.city or None,
                "province": addr.province or None,
                "country": addr.country or None,
                "zip": addr.zip or None,
                "company": addr.company or None,
                "firstName": addr.first_name or None,
                "lastName": addr.last_name or None,
            }
            return {k: v for k, v in mapped.items() if v is not None}

        gql_items: list[dict] = []
        for item in self.line_items:
            entry: dict = {
                "title": item.title,
                "quantity": item.quantity,
                "originalUnitPriceWithCurrency": {
                    "amount": str(item.price),
                    "currencyCode": currency,
                },
                "taxable": item.taxable,
            }
            if item.sku:
                entry["sku"] = item.sku
            gql_items.append(entry)

        draft_input: dict = {
            "lineItems": gql_items,
            "taxExempt": self.tax_exempt,
            "presentmentCurrencyCode": currency,
        }
        if self.email:
            draft_input["email"] = str(self.email)
        if self.note:
            draft_input["note"] = self.note
        if self.tags:
            if isinstance(self.tags, list):
                tag_list = [str(t).strip() for t in self.tags if str(t).strip()]
            else:
                tag_list = [t.strip() for t in str(self.tags).split(",") if t.strip()]
            if tag_list:
                draft_input["tags"] = tag_list
        if self.customer and self.customer.id:
            cid = str(self.customer.id)
            if not cid.startswith("gid://"):
                cid = f"gid://shopify/Customer/{cid}"
            draft_input["purchasingEntity"] = {"customerId": cid}
        if self.shipping_address:
            addr = _format_address(self.shipping_address)
            if addr:
                draft_input["shippingAddress"] = addr
        if self.billing_address:
            addr = _format_address(self.billing_address)
            if addr:
                draft_input["billingAddress"] = addr
        if self.applied_discount and float(self.applied_discount.value or 0) > 0:
            draft_input["appliedDiscount"] = {
                "description": self.applied_discount.description,
                "valueType": self.applied_discount.value_type.upper(),
                "value": float(self.applied_discount.value),
                "title": self.applied_discount.title,
            }
        if self.use_customer_default_address:
            draft_input["useCustomerDefaultAddress"] = True
        return draft_input


class ShopifyDraftOrderResult(BaseModel):
    draft_order_id: str
    name: str | None = None
    total_price: str | None = None
    customer_id: str | None = None
    status: str | None = None
