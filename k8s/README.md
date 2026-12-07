# Deploying to Kubernetes

Operational companion to `gateway-secrets.example.yaml` and the manifests in the
repository root.

## Required Secret keys

The `gateway-secrets` Kubernetes Secret **must** exist in the workload namespace
or the API/worker pods crash-loop (`envFrom secretRef` to a missing Secret
fails every startup). Values here are placeholders — the app refuses to boot
in production with missing, blank, or placeholder values.

| Key | Purpose |
|-----|---------|
| `HUBSPOT_ACCESS_TOKEN` | HubSpot public-app / user access token |
| `HUBSPOT_CLIENT_SECRET` | HubSpot webhook client secret (HMAC signing) |
| `SHOPIFY_ACCESS_TOKEN` | Shopify Admin API token |
| `SHOPIFY_STORE_URL` | e.g. `your-store.myshopify.com` (no scheme) |
| `AIRTABLE_API_KEY` | Airtable personal access token |
| `AIRTABLE_BASE_ID` | Airtable base id (`app...`) |
| `ERROR_WEBHOOK_URL` | Notification webhook (Make.com etc.) |
| `SUCCESS_WEBHOOK_URL` | Notification webhook |
| `ALERT_WEBHOOK_URL` | Notification webhook |
| `REDIS_PASSWORD` | Redis password (must match `redis-statefulset.yaml`) |
| `REDIS_URL` | Full connection string incl. password, e.g. `redis://:<password>@redis-service:6379/0` |

Provision the real secret through a pipeline rather than plain text:

* **Sealed Secrets** — `kubeseal` encrypts the manifest for your cluster.
* **External Secrets Operator** — pull from AWS Secrets Manager / GCP Secret
  Manager / Azure Key Vault.
* **CI secret injection** — deploy-job variables set by your CD platform.

## Preflight

```bash
./scripts/preflight.sh <namespace>   # fails if gateway-secrets / env-config missing
```

## Apply order

```bash
kubectl apply -f configmap.yaml
kubectl apply -f gateway-secrets.yaml     # the REAL secret (never the example)
kubectl apply -f redis-service.yaml
kubectl apply -f redis-statefulset.yaml
kubectl apply -f networkpolicy.yaml
kubectl apply -f fastapi-service.yaml
kubectl apply -f fastapi-deployment.yaml
kubectl apply -f worker-deployment.yaml
```

## Operational notes

* **Probes** — both the liveness and readiness probes hit `/health`. The
  endpoint returns 503 when Redis or Celery is down (or, in production, when
  any external API rejects our credentials), so a broken backend drains and
  the pod is restarted instead of silently dropping work.
* **Redis durability** — `redis-statefulset.yaml` uses a StatefulSet + PVC +
  AOF, so idempotency keys, rate-limit state and broker messages survive pod
  restarts. For a managed option (ElastiCache / Upstash / Azure), point
  `REDIS_URL` at it and drop the StatefulSet + NetworkPolicy.
* **Trust proxy headers** — keep `TRUST_PROXY_HEADERS=false` unless traffic
  reaches the service exclusively through a proxy/load balancer that strips
  client-supplied `X-Forwarded-*`. When enabled behind an upstream LB, the
  API also reconstructs the forwarded scheme/host so HubSpot signature v3
  matches the public URL.
* **Outbound idempotency** — Celery runs with `acks_late`, so a worker crash
  between "draft order created" and "success acknowledged" causes a redelivery.
  The next attempt reconciles by searching Shopify for the
  `hubspot-deal:{deal_id}` tag instead of blindly creating a second draft
  order (`app/services/shopify_service.py::find_draft_order_by_deal`), and
  the worker's own `workflow:hubspot:{deal_id}` state short-circuits repeat
  work.

## Dead-letter queue (DLQ)

Terminal failures (bad credentials, invalid payloads, missing catalog
mappings, Shopify user errors) are **never retried**. They are written to the
Redis list `dlq:hubspot` and can be inspected or re-driven:

```bash
python -m app.core.dead_letter --list
python -m app.core.dead_letter --replay
```

The ingress idempotency key is cleared automatically on terminal failure, so
a fixed redrive is actionable.