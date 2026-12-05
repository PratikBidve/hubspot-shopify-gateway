# At-most-once Draft Order via provider-side tag reconciliation

We persist `hubspot-deal:{deal_id}` as a tag on every Shopify Draft Order and reconcile by `tag:{deal_id}` before creating, in addition to Redis idempotency and workflow state. This lets a crashed worker that posted successfully but died before recording success be safely retried without duplication — the provider, not Redis, is the durable truth.

Considered: Redis-only dedupe, or Postgres outbox. Redis alone fails on crash-after-POST. Postgres outbox would guarantee exactly-once locally but needs distributed transaction with Shopify. Tag reconciliation is simpler and provider-backed.
