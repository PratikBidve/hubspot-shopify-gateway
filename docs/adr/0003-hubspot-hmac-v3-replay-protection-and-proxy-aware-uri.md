# HubSpot HMAC v3 replay protection with proxy-aware canonical URI

We verify `X-HubSpot-Signature-V3` as `base64(HMAC(method+normalized URI+body+timestamp))` with a 5-minute `timestamp` window and 60s future skew, and rebuild the URI from `X-Forwarded-Proto/Host` only when `TRUST_PROXY_HEADERS=true`. This handles TLS-terminating proxies where `request.url` would otherwise be `http://pod:8000` while HubSpot signed `https://public-host`, without opening IP spoofing when not behind a trusted proxy.
