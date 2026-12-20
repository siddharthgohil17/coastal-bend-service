import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from app.api import admin_page, routes
from app.core.logging import RequestLogMiddleware, configure_logging, http_requests
from app.core.tenants import bootstrap_tenants, demo_tenant_id
from app.db.session import DatabaseNotConfiguredError, dispose_engine, get_engine

configure_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await bootstrap_tenants()
        if os.getenv("AUTO_INGEST_ON_STARTUP", "false").lower() == "true":
            from app.services.ingest import bundled_files, ingest_files

            await ingest_files(demo_tenant_id(), *bundled_files())
    except Exception as exc:  # keep serving /health even if the DB is not ready
        logger.error("startup tasks failed", extra={"error": type(exc).__name__})
    yield
    await dispose_engine()


app = FastAPI(
    title="Coastal Bend Member Service",
    description="Tenant-scoped member ingestion and golden record API",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(RequestLogMiddleware)
app.include_router(routes.router)
app.include_router(admin_page.router)


def _not_ready(database_state: str) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"status": "not_ready", "database": database_state},
    )


@app.get("/health", tags=["Health"])
async def health():
    return {"status": "healthy"}


@app.get("/ready", tags=["Health"])
async def readiness():
    try:
        engine = get_engine()
    except DatabaseNotConfiguredError:
        logger.error("Readiness check failed: DATABASE_URL is not configured")
        raise _not_ready("not_configured")

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Readiness check failed: database unavailable")
        raise _not_ready("unavailable")

    return {"status": "ready", "database": "connected"}


@app.get("/metrics", response_class=PlainTextResponse, tags=["Health"])
async def metrics():
    lines = ["# TYPE http_requests_total counter"]
    for (method, route, status), n in sorted(http_requests.items()):
        lines.append(f'http_requests_total{{method="{method}",route="{route}",status="{status}"}} {n}')
    return "\n".join(lines) + "\n"
