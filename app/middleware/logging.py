"""Request/response access logging middleware with trace_id propagation."""

from __future__ import annotations

import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.logging import get_logger, trace_id_var
from app.core.net import get_client_ip

logger = get_logger("gateway.access")


class LoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get("X-Request-ID") or request.headers.get("X-Trace-ID")
        trace_id = incoming or str(uuid.uuid4())
        request.state.trace_id = trace_id
        request.state.request_id = trace_id
        token = trace_id_var.set(trace_id)
        start = time.perf_counter()

        logger.info(
            "incoming_request",
            method=request.method,
            path=request.url.path,
            client=get_client_ip(request),
            trace_id=trace_id,
        )

        try:
            response: Response = await call_next(request)
        finally:
            trace_id_var.reset(token)

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.info(
            "request_completed",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=duration_ms,
            trace_id=trace_id,
        )
        response.headers["X-Request-ID"] = trace_id
        response.headers["X-Trace-ID"] = trace_id
        return response
