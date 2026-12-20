import json
import os
import secrets
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects.postgresql import insert

from app.core.ratelimit import limiter
from app.core.tenants import hash_key
from app.db.session import dispose_engine, get_sessionmaker
from app.main import app
from app.models.tables import Tenant

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    # Apply migrations once per test session (CI starts from an empty database).
    if os.getenv("DATABASE_URL"):
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


@pytest.fixture(autouse=True)
async def close_db_connections():
    # Each test runs on its own event loop; asyncpg connections are bound to
    # the loop that opened them, so drop pooled connections after every test.
    limiter.reset()
    yield
    await dispose_engine()


@pytest.fixture
def make_tenant():
    """Create an isolated tenant with its own API key: returns (tenant_id, api_key)."""

    async def _make(is_demo: bool = False) -> tuple[str, str]:
        tenant_id = f"test-{secrets.token_hex(6)}"
        api_key = secrets.token_urlsafe(24)
        async with get_sessionmaker()() as s, s.begin():
            await s.execute(
                insert(Tenant).values(
                    id=tenant_id, name=tenant_id, api_key_hash=hash_key(api_key), is_demo=is_demo
                )
            )
        return tenant_id, api_key

    return _make


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def write_page(tmp_path):
    """Write a members page file with the given snapshot date and records."""

    def _write(name: str, snapshot_date: str, records: list[dict]) -> Path:
        path = tmp_path / name
        path.write_text(
            json.dumps({"snapshot_date": snapshot_date, "page": 1, "data": records}),
            encoding="utf-8",
        )
        return path

    return _write


def member(member_id: str, **overrides) -> dict:
    """A valid synthetic member record; override any field."""
    rec = {
        "member_id": member_id,
        "first_name": "Test",
        "last_name": "Person",
        "sex": "F",
        "birth_year": 1960,
        "preferred_language": "en",
        "phone": "(303) 555-0100",
        "care_manager": "Tester A.",
        "risk_level": "High",
        "open_gaps": ["GSD"],
        "last_contact_at": None,
        "last_contact_outcome": None,
        "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
        "deceased_date": None,
    }
    rec.update(overrides)
    return rec
