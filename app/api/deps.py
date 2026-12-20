from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import limit_for, limiter
from app.core.tenants import hash_key
from app.db.session import get_sessionmaker
from app.models.tables import Tenant


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


@dataclass(frozen=True)
class TenantContext:
    id: str
    is_demo: bool


async def get_tenant(
    request: Request,
    x_api_key: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> TenantContext:
    """Resolve the tenant from the API key on the server. Clients never send a tenant id."""
    if not x_api_key:
        raise HTTPException(status_code=401, detail="missing X-API-Key header")
    key_hash = hash_key(x_api_key)
    row = (
        await session.execute(
            select(Tenant.id, Tenant.is_demo).where(Tenant.api_key_hash == key_hash)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=401, detail="invalid API key")

    retry_after = limiter.check(key_hash, limit_for(row.is_demo))
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="rate limit exceeded",
            headers={"Retry-After": str(int(retry_after))},
        )
    request.state.tenant_id = row.id
    return TenantContext(id=row.id, is_demo=row.is_demo)
