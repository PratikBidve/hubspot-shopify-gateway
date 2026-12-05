# Retry taxonomy that honours Retry-After and distinguishes terminal failures

We retry only `408, 429, 5xx, timeouts` with `2^n` backoff or exact `Retry-After` when present, for at most 5 attempts. `400,401,403,404,409,422, catalog validation, enrichment validation` are terminal — we persist to `FAILED`, alert, enqueue to `dlq:hubspot`, clear the idempotency key, and never retry. This prevents burning quota on bad credentials or missing SKUs while preserving tolerant replay for real outages after the root cause is fixed.

Considered: retry everything, or circuit breaker on every service. Retry-everything would spam Shopify on user error. Full circuit breaker is overkill at current throughput and would mask `429 Retry-After` precision.
