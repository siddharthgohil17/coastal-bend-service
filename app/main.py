import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from app.db.session import DatabaseNotConfiguredError, dispose_engine, get_engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await dispose_engine()


app = FastAPI(
    title="Coastal Bend Member Service",
    description="Tenant-scoped member ingestion and golden record API",
    version="1.0.0",
    lifespan=lifespan,
)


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
