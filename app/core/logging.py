"""Structured JSON logs. Only safe fields: never member data, bodies or raw URLs."""

import json
import logging
import sys
import time
import uuid
from collections import Counter
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Extra keys allowed into log lines. Anything else passed via `extra` is dropped.
SAFE_KEYS = {
    "request_id", "method", "route", "status", "duration_ms", "tenant_id",
    "run_id", "counts", "error",
}

# In-process counters for /metrics.
http_requests: Counter = Counter()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            line["request_id"] = rid
        for key in SAFE_KEYS:
            if key in record.__dict__:
                line[key] = record.__dict__[key]
        if record.exc_info:
            # Exception type only: messages from drivers can echo values.
            line["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(line, default=str)


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # Uvicorn's access log prints raw paths and query strings; we log our own.
    logging.getLogger("uvicorn.access").disabled = True


class RequestLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("x-request-id") or str(uuid.uuid4())
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            return response
        finally:
            route = request.scope.get("route")
            template = getattr(route, "path", "unmatched")
            http_requests[(request.method, template, status)] += 1
            logging.getLogger("app.request").info(
                "request",
                extra={
                    "method": request.method,
                    "route": template,  # template like /v1/members, never raw values
                    "status": status,
                    "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                    "tenant_id": getattr(request.state, "tenant_id", None),
                },
            )
            request_id_var.reset(token)
