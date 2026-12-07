#!/usr/bin/env bash
# Preflight checks before deploying to a Kubernetes namespace.
# Fails if the Secret / ConfigMap the workloads need are not provisioned, so
# you never roll out pods that CrashLoop because a secretRef is missing.
set -euo pipefail

NS="${1:-default}"

echo "Preflight for namespace: ${NS}"

if ! kubectl get secret gateway-secrets -n "${NS}" >/dev/null 2>&1; then
  echo "ERROR: Kubernetes Secret 'gateway-secrets' not found in namespace '${NS}'." >&2
  echo "       Provision it (see gateway-secrets.example.yaml + k8s/README), then rerun." >&2
  exit 1
fi

if ! kubectl get configmap env-config -n "${NS}" >/dev/null 2>&1; then
  echo "ERROR: ConfigMap 'env-config' not found in namespace '${NS}'." >&2
  exit 1
fi

# Verify the required secret keys exist (fail fast on misnamed values).
for key in \
  HUBSPOT_ACCESS_TOKEN HUBSPOT_CLIENT_SECRET \
  SHOPIFY_STORE_URL \
  AIRTABLE_API_KEY AIRTABLE_BASE_ID \
  ERROR_WEBHOOK_URL SUCCESS_WEBHOOK_URL ALERT_WEBHOOK_URL \
  REDIS_PASSWORD REDIS_URL; do
  if ! kubectl get secret gateway-secrets -n "${NS}" -o jsonpath="{.data['${key}']}" 2>/dev/null | grep -q '.'; then
    echo "ERROR: Secret 'gateway-secrets' is missing the key '${key}' in namespace '${NS}'." >&2
    exit 1
  fi
done

has_shopify_token=$(kubectl get secret gateway-secrets -n "${NS}" -o jsonpath="{.data['SHOPIFY_ACCESS_TOKEN']}" 2>/dev/null || true)
has_shopify_cid=$(kubectl get secret gateway-secrets -n "${NS}" -o jsonpath="{.data['SHOPIFY_CLIENT_ID']}" 2>/dev/null || true)
has_shopify_csec=$(kubectl get secret gateway-secrets -n "${NS}" -o jsonpath="{.data['SHOPIFY_CLIENT_SECRET']}" 2>/dev/null || true)
if [ -z "${has_shopify_token}" ] && { [ -z "${has_shopify_cid}" ] || [ -z "${has_shopify_csec}" ]; }; then
  echo "ERROR: Secret 'gateway-secrets' must set either SHOPIFY_ACCESS_TOKEN or both SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET." >&2
  exit 1
fi

echo "OK: preflight passed for namespace '${NS}'."