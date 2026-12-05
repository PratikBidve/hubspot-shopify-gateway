"""Pydantic schemas for HubSpot deal payloads."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class HubSpotWebhookPayload(BaseModel):
    """Inbound HubSpot deal-close webhook body."""

    deal_id: str = Field(..., description="HubSpot deal object ID")
    event_id: str | None = None
    subscription_type: str | None = None
    property_name: str | None = None
    property_value: str | None = None

    @field_validator("deal_id", mode="before")
    @classmethod
    def coerce_deal_id(cls, v: object) -> str:
        if v is None:
            raise ValueError("deal_id is required")
        return str(v)


class LineItem(BaseModel):
    sku: str
    quantity: int = Field(ge=1)
    title: str | None = None
    price: float | None = None
    discount_percentage: float = 0.0
    hubspot_line_item_id: str | None = None


class ContactInfo(BaseModel):
    email: str
    first_name: str = ""
    last_name: str = ""
    phone: str = ""
    contact_id: str | None = None


class CompanyInfo(BaseModel):
    company_id: str = ""
    company_name: str = ""
    company_address: str = ""
    company_city: str = ""
    company_country: str = ""


class DealBundle(BaseModel):
    """Fully extracted HubSpot deal context."""

    deal_id: str
    deal_name: str = ""
    amount: float | None = None
    billing_address: str = ""
    billing_city: str = ""
    billing_country: str = ""
    billing_postal_code: str = ""
    delivery_address: str = ""
    delivery_city: str = ""
    delivery_country: str = ""
    delivery_zip: str = ""
    payment_condition: str = ""
    discount_percentage: float = 0.0
    currency_code: str | None = None
    company: CompanyInfo | None = None
    contact: ContactInfo | None = None
    line_items: list[LineItem] = Field(default_factory=list)
    raw_payload: dict = Field(default_factory=dict)

    def needs_enrichment(self) -> bool:
        """True when SKUs / email are missing or malformed."""
        if not self.contact or not self.contact.email:
            return True
        if not self.line_items:
            return True
        for item in self.line_items:
            sku = (item.sku or "").strip()
            if not sku or sku.lower() in {"n/a", "unknown", "null", "none", "-"}:
                return True
            if item.quantity < 1:
                return True
        return False
