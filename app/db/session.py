import os

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

load_dotenv()


class DatabaseNotConfiguredError(RuntimeError):
    """Raised when DATABASE_URL is missing."""


def to_async_database_url(url: str) -> str:
    # Hosts like Render hand out "postgresql://" (or "postgres://") URLs;
    # SQLAlchemy needs the asyncpg driver named in the scheme.
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix):]
    return url


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    # Created on first use, not at import, so the app can start (and serve
    # /health) even when DATABASE_URL is not configured.
    global _engine
    if _engine is None:
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            raise DatabaseNotConfiguredError(
                "DATABASE_URL environment variable is not configured"
            )
        _engine = create_async_engine(
            to_async_database_url(database_url),
            echo=False,
            pool_pre_ping=True,
        )
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
        )
    return _sessionmaker


async def dispose_engine() -> None:
    # Close pooled connections; safe to call when no engine was created.
    if _engine is not None:
        await _engine.dispose()
