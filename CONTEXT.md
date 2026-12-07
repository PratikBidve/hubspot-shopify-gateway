# HubSpot-Shopify Gateway Context

Middleware that converts a HubSpot closed deal into an at-most-once Shopify Draft Order, bridging revenue operations with commerce fulfillment.

## Language

**Deal**:
A HubSpot deal representing a commercial agreement to be fulfilled as a Shopify order.
_Avoid_: Opportunity, ticket

**Company**:
The buying organization attached to a Deal.
_Avoid_: Account, client

**Contact**:
The person within a Company who will become the Shopify Customer.
_Avoid_: Lead, buyer

**Line Item**:
A single SKU + quantity + price entry from a Deal, mapped to a Shopify Draft Order line.
_Avoid_: Item, product

**Draft Order**:
A Shopify draft order stamped with `hubspot-deal:{deal_id}` — the durable evidence that a Deal has been fulfilled.
_Avoid_: Order, cart

**Customer**:
A Shopify customer record, deduplicated by email (`resolve_or_create_customer`).
_Avoid_: Contact (once in Shopify), user

**SKU**:
The catalog identifier validated against Airtable Inventory.
_Avoid_: Product code, article

**Catalog**:
Airtable Inventory as system of record for price, stock, and pricing rules.
_Avoid_: Database, sheet

**DealBundle**:
The enriched extraction of Deal + Company + Contact + Line Items from HubSpot.
_Avoid_: Payload, bundle

**Enrichment**:
Pydantic-validated LLM + heuristic fallback that recovers missing email/SKU from unstructured notes.
_Avoid_: AI magic, parser

**Idempotency Key**:
`idempotency:hubspot:{deal_id}` Redis key (TTL 24h) that makes webhook ingestion at-most-once.
_Avoid_: Duplicate key

**Workflow**:
Durable per-deal state machine `RECEIVED → CLAIMED → VALIDATED → DRAFT_ORDER_CREATING → DRAFT_ORDER_CREATED → COMPLETED` persisted in `workflow:hubspot:{deal_id}`.
_Avoid_: Status, job state

**DLQ**:
`dlq:hubspot` Redis list of terminal failures for manual review and `dlq-replay`.
_Avoid_: Error queue, failed jobs
