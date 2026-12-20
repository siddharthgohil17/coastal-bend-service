"""Tenants and API keys. A request's tenant is resolved on the server from its key.

- Demo tenant: synthetic data only, key from DEMO_API_KEY (set it empty to disable).
- Other tenants: TENANT_API_KEYS="id:Name:key;id2:Name2:key2" (a secret).
Keys are stored only as SHA-256 hashes.
"""

import hashlib
import logging
import os
from dataclasses import dataclass

from sqlalchemy.dialects.postgresql import insert

from app.db.session import get_sessionmaker
from app.models.tables import Tenant

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TenantConfig:
    id: str
    name: str
    api_key: str
    is_demo: bool


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def demo_tenant_id() -> str:
    return os.getenv("DEMO_TENANT_ID", "coastal-bend-demo")


def configured_tenants() -> list[TenantConfig]:
    tenants = []
    demo_key = os.getenv("DEMO_API_KEY", "coastal-demo-key")
    if demo_key:
        tenants.append(
            TenantConfig(
                demo_tenant_id(),
                "Coastal Bend Health Alliance (synthetic demo)",
                demo_key,
                True,
            )
        )
    for entry in filter(None, (e.strip() for e in os.getenv("TENANT_API_KEYS", "").split(";"))):
        tenant_id, name, key = (part.strip() for part in entry.split(":", 2))
        tenants.append(TenantConfig(tenant_id, name, key, False))
    return tenants


async def bootstrap_tenants() -> None:
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as s, s.begin():
        for t in configured_tenants():
            stmt = insert(Tenant).values(
                id=t.id, name=t.name, api_key_hash=hash_key(t.api_key), is_demo=t.is_demo
            )
            await s.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Tenant.id],
                    set_={
                        "name": stmt.excluded.name,
                        "api_key_hash": stmt.excluded.api_key_hash,
                        "is_demo": stmt.excluded.is_demo,
                    },
                )
            )
    logger.info("tenants bootstrapped")
