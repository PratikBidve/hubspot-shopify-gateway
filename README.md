# HubSpot-Shopify Gateway (V3.0)

Production-grade, AI-enhanced middleware that bridges **HubSpot deal-close events** (2026-09 date-based API + batch webhooks) with **Shopify 2026-10 Pure GraphQL Draft Orders** (Client Credentials OAuth) and **Airtable catalog validation**.

## System Architecture

```
                    ┌─────────────────────────────────────────────┐
                    │           HubSpot CRM (Deal Closed)         │
                    └──────────────────────┬──────────────────────┘
                                           │ POST + HMAC
                                           ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  FastAPI  POST /api/v1/webhooks/hubspot/deal-close                       │
│  ├─ Verify HubSpot HMAC (401 if invalid)                                 │
│  ├─ Redis idempotency:hubspot:{deal_id}  TTL 24h  (200 if duplicate)     │
│  └─ Enqueue Celery task  →  HTTP 202 Accepted  (<50ms)                   │
└──────────────────────────────┬───────────────────────────────────────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │  Redis  (broker)    │
                    └──────────┬──────────┘
                               │
                               ▼
              ┌────────────────────────────────┐
              │  Celery: process_hubspot_deal  │
              │  retries=5  backoff=2^n        │
              └───────────────┬────────────────┘
                              │
        ┌─────────────────────┼─────────────────────┐
        ▼                     ▼                     ▼
 ┌─────────────┐      ┌──────────────┐      ┌──────────────┐
 │  HubSpot    │      │ AI Enrichment│      │  Airtable    │
 │  Deal / Co  │─────▶│ LLM + Pydantic│────▶│  SKU / Stock │
 │  Contact /  │      │ fallback     │      │  Pricing     │
 │  Line Items │      └──────────────┘      └──────┬───────┘
 └─────────────┘                                   │
        │                                          │ alert if OOS
        ▼                                          ▼
 ┌─────────────────────────────────────────────────────────┐
 │  Shopify                                                 │
 │  1. Customer dedupe by email (find or create)            │
 │  2. Draft Order POST  →  log id / total / customer_id    │
 └─────────────────────────────────────────────────────────┘
```

## Quickstart

```bash
cp .env.example .env
# Fill in HubSpot / Shopify / Airtable credentials (optional for tests)

docker compose up --build

# Or run the full V3.0 local end-to-end demo with mock APIs:
ENV_FILE=.env.demo docker compose --profile demo up --build
```

| Service | URL |
|---------|-----|
| API + docs | http://localhost:8000/docs |
| Health | http://localhost:8000/health |
| Redis | localhost:6379 |

Compose starts **FastAPI**, **Redis**, and a **Celery worker**.

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Service info |
| `GET` | `/livez` | Pure process liveness (zero external calls) |
| `GET` | `/readyz` | Core readiness (Redis + Celery workers) |
| `GET` | `/health` | Deep diagnostics (Redis, Celery, HubSpot, Shopify GraphQL, Airtable) |
| `POST` | `/api/v1/webhooks/hubspot/deal-close` | Secure single/batch deal-close ingestion (up to 100 events) |

### Curl examples

**Deal-close webhook (with HMAC):**

```bash
BODY='{"deal_id":"123456789","subscription_type":"deal.propertyChange"}'
SECRET='your-hubspot-client-secret'
SIG=$(python -c "import hashlib,os; print(hashlib.sha256((os.environ['SECRET']+'''$BODY''').encode()).hexdigest())" )
# Or compute: SHA256(client_secret + raw_body)

curl -s -X POST http://localhost:8000/api/v1/webhooks/hubspot/deal-close \
  -H "Content-Type: application/json" \
  -H "X-HubSpot-Signature: ${SIG}" \
  -d "$BODY"
# → 202 {"status":"accepted","deal_id":"123456789","trace_id":"..."}
```

**Health probe:**

```bash
curl -s http://localhost:8000/health | jq
```

## Pipeline Behaviour

1. **HubSpot Extraction** — Deal, Company, Contact, Line Items (`hubspot_service.py`)
2. **AI Enrichment Fallback** — If SKUs / email are missing or malformed, a Pydantic-validated LLM parser (OpenAI / Anthropic) or heuristic extractor recovers structured fields (`ai_enrichment.py`)
3. **Shopify Customer Dedup** — Lookup by email; create if absent (`shopify_service.py`)
4. **Airtable Catalog Validation** — Live stock + pricing rules; alerts on missing / OOS SKUs (`airtable_service.py`)
5. **Draft Order Creation (at most one per deal)** — Validated `ShopifyDraftOrderInput` → Shopify Admin API. The draft carries a `hubspot-deal:{deal_id}` tag; a crashed attempt's draft is found and reused instead of duplicated. Structured JSON log of draft order id, total, customer id

## Reliability & Observability

- **Celery retries with a precise retry taxonomy** — only *transient* failures
  are retried: connect/read timeouts, DNS/connection errors, `408`, `429`
  (honouring `Retry-After`) and most `5xx` (`max_retries=5`,
  `backoff=2^n`). Non-retryable failures (`400/401/403/404/409/422`, catalog
  or enrichment validation failures, missing business data) are **never
  retried** — they are persisted to a structured workflow state, alerted, and
  written to the Redis dead-letter queue (`dlq:hubspot`) for manual review.
- **At-most-once Draft Orders** — a per-deal workflow state machine
  (`workflow:hubspot:{deal_id}`: RECEIVED → CLAIMED → VALIDATED →
  DRAFT_ORDER_CREATING → DRAFT_ORDER_CREATED(id) → COMPLETED) plus a
  provider-side reconciliation: every draft order carries a
  `hubspot-deal:{deal_id}` tag; before creating, the worker searches Shopify
  and reuses a draft a crashed attempt may already have produced.
- **structlog** JSON logs with `trace_id`, `deal_id`, `shopify_draft_order_id`,
  `duration_ms`.
- Idempotency keys `idempotency:hubspot:{deal_id}` (24h TTL).

### Dead-letter queue

```bash
python -m app.core.dead_letter --list      # inspect terminal failures
python -m app.core.dead_letter --replay    # re-enqueue as Celery tasks
```

### Production configuration

The application **fails to boot** (before opening a port) when configuration is
invalid for the environment:

- Unexpected configuration is rejected (`extra="forbid"`).
- In `production`, missing / blank / `test-*` / `demo-*` / placeholder secrets
  or webhook URLs abort startup.
- `demo` behaviour (`mock_server.py`) only runs when `ENVIRONMENT=demo`.
- `TRUST_PROXY_HEADERS` defaults to `false`; enable it only behind a trusted
  proxy/LB that strips client-supplied `X-Forwarded-*`.

See `k8s/README.md` for the Kubernetes deployment guide (Secrets,
StatefulSet Redis + auth, NetworkPolicy, preflight) and
`gateway-secrets.example.yaml` for the required secret keys.

## Running Tests

No real credentials required — all external APIs are mocked.

```bash
pip install -r requirements.txt
pytest tests/ -v
```

## Project Structure

```
app/
├── main.py                     # FastAPI entrypoint (docs disabled in prod)
├── config.py                   # pydantic-settings — fail-fast validation
├── api/v1/
│   ├── webhooks.py             # POST /webhooks/hubspot/deal-close
│   └── health.py               # GET /health (honest probes)
├── core/
│   ├── security.py             # HubSpot HMAC v1/v2/v3 + replay protection
│   ├── idempotency.py          # Redis SETNX keys
│   ├── workflow.py             # per-deal workflow state machine
│   ├── dead_letter.py          # DLQ for terminal failures (+ replay CLI)
│   ├── net.py                  # Proxy-aware client IP resolution
│   ├── logging.py              # structlog JSON
│   └── exceptions.py           # retryable vs terminal taxonomy
├── schemas/
│   ├── hubspot.py
│   ├── shopify.py              # Draft Order payload models
│   └── enrichment.py
├── services/
│   ├── hubspot_service.py
│   ├── shopify_service.py      # dedup + tag reconciliation
│   ├── airtable_service.py
│   ├── ai_enrichment.py
│   └── alert_service.py
├── workers/
│   ├── celery_app.py
│   └── tasks.py                # process_hubspot_deal (retry contract)
└── clients/http.py             # httpx + retryable/terminal classification
k8s/                            # deployment guide (secrets, probes, Redis)
scripts/preflight.sh            # fails if gateway-secrets missing
tests/
├── test_pipeline.py            # Full mocked E2E pipeline
├── test_config_failfast.py     # production config validation
├── test_http_taxonomy.py       # retryable vs terminal mapping
├── test_workflow_and_taxonomy.py
└── ...
```

## Tech Stack

FastAPI · Celery · Redis · httpx · structlog · Pydantic v2 · Docker Compose
