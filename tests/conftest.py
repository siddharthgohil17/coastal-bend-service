import pytest

from app.db.session import engine


@pytest.fixture(autouse=True)
async def dispose_engine():
    # Each test runs on its own event loop; asyncpg connections are bound to
    # the loop that opened them, so drop pooled connections after every test.
    yield
    await engine.dispose()
