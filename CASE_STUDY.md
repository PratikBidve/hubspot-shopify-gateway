# Case Study — HubSpot-Shopify Gateway
**From Human 10-min Entry to 17-sec Tolerant Automation**

## The Friction (Before)
At a European B2B packaging company, a team did this *as humans* for every HubSpot closed deal:
1. Read HubSpot deal → company → contact → line items
2. Check Shopify: `Find customer by email` → if missing, create customer → dedupe logic
3. Create Shopify Draft Order with line items, pricing, discount, addresses
4. Verify in Airtable catalog (SKU, stock, price) — alert if OOS/missing
5. Mirror same data into CRM + email stakeholders

**Time:** 7-10 minutes per deal. **Risk:** Typo, missed SKU, duplicate customer, and `Make/Zapier` automation that **failed silently** on API limits or token expiry — data loss on spike, no replay, no trace.

## The System (After)
**Single middleware:** `HubSpot → FastAPI 202 <50ms → Redis → Celery+Redis workers → HubSpot extract → AI/Pydantic enrichment fallback → Shopify dedup → Airtable validation → Shopify Draft Order (at-most-once)`

**Architecture decisions (why it lasts):**
*   **At-most-once draft:** `Redis ingress dedupe (24h) + workflow state machine (RECEIVED→COMPLETED) + Shopify tag `hubspot-deal:{id}` reconciliation`. If worker crashes after POST, next retry finds existing draft by tag and reuses — never duplicates. This is the guarantee Make cannot give.
*   **Tolerant, not blind retries:** `408,429,5xx + timeouts → retry 5x with backoff/Retry-After`. `400,401,403,404,409,422 + catalog validation → terminal, DLQ + webhook alert, idempotency cleared for manual redrive`. Never burns retries on bad data.
*   **Secure ingress:** HubSpot HMAC v1/v2/v3 with 5-min replay window + proxy-aware canonical URI + rate limit 30/m + 100k body cap. Before this, the legacy webhook had no signature verification.
*   **Honest health:** `GET /livez` (process liveness), `GET /readyz` (Redis + Celery core readiness), and `GET /health` (deep diagnostics probing Redis, Celery, HubSpot, Shopify GraphQL `{ shop { id } }`, and Airtable). In prod, `auth_error → 503` drains pod and pages on-call. K8s-ready: non-root image, NetworkPolicy, StatefulSet Redis.
*   **Observable:** `structlog` JSON `trace_id/deal_id/shopify_draft_order_id/duration_ms` + `DLQ dlq:hubspot` with `python -m app.core.dead_letter --replay`. No silent loss.

## The Outcome
*   **17 seconds** from HubSpot event to Shopify Draft Order + confirmation email to all stakeholders (vs 10 min human).
*   **Zero dropped payloads** on traffic spike or third-party timeout — Celery retries with backoff, then DLQ.
*   **At-most-once** — one deal never creates two draft orders, even on crash/retry.
*   **Still in production** — used daily since 2024, extended to full `Shopify catalog → custom DB (Django)` migration.

## Tech
`FastAPI · Celery+Redis · httpx · Pydantic v2 · structlog · Shopify 2026-10 Pure GraphQL + Client Credentials OAuth · HubSpot 2026-09 Batch API · Airtable · Docker Compose · Azure AKS` | `109 tests` | `ENVIRONMENT=development/demo/production` with fail-fast `extra="forbid"` config.

## What This Means for Your Business
If you do `HubSpot/CRM → Shopify/Orders/Sheet → WhatsApp/Mail` by human or fragile no-code:
*   This service replaces the fragile link with a tolerant, auditable one.
*   Demo in 15 min with mock APIs — no creds needed.
*   14-day fixed-price install + monthly reliability retainer (monitoring, DLQ, DPDP guardrails).

**Contact:** Prateek A. Bidve — prateekbidve@gmail.com — linkedin.com/in/prateekbidve — Built while learning from B2B sales 2015→2023, now AI Systems Integration & Reliability Engineer.
