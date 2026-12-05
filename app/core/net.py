"""Client IP resolution behind trusted proxies."""

from __future__ import annotations

from starlette.requests import Request

from app.config import get_settings


def get_client_ip(request: Request) -> str:
    """
    Resolve the real client IP address.

    ``trust_proxy_headers`` is OFF by default. When enabled (behind a trusted
    proxy / load balancer that strips client-supplied headers) it honours
    ``X-Forwarded-For`` (first entry) then ``X-Real-IP``, falling back to the
    direct socket peer. Without it, only the direct peer is used — clients
    cannot spoof IPs to bypass IP-based rate limiting.
    """
    settings = get_settings()

    if settings.trust_proxy_headers:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            # X-Forwarded-For is a comma-separated chain; the leftmost
            # entry is the original client (proxies append on the right).
            client_hop_ip = forwarded.split(",")[0].strip()
            if client_hop_ip:
                return client_hop_ip
        real_ip = request.headers.get("X-Real-IP")
        if real_ip:
            return real_ip.strip()

    return request.client.host if request.client else "unknown"
