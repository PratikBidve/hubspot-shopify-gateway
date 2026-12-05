"""Pydantic schemas for AI enrichment output."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class EnrichedLineItem(BaseModel):
    sku: str = Field(..., min_length=1)
    quantity: int = Field(ge=1)
    title: str | None = None
    price: float | None = None

    @field_validator("sku")
    @classmethod
    def normalize_sku(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned or cleaned.lower() in {"n/a", "unknown", "null", "none", "-"}:
            raise ValueError("SKU is missing or invalid")
        return cleaned


class EnrichedDealData(BaseModel):
    """Structured output from the LLM enrichment parser."""

    customer_email: str
    customer_first_name: str = ""
    customer_last_name: str = ""
    line_items: list[EnrichedLineItem] = Field(min_length=1)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    notes: str | None = None

    @field_validator("customer_email")
    @classmethod
    def email_required(cls, v: str) -> str:
        if not v or "@" not in str(v):
            raise ValueError("customer_email must be a valid email")
        return str(v).strip().lower()
