import pytest

from app.db.session import dispose_engine


@pytest.fixture(autouse=True)
async def close_db_connections():
    # Each test runs on its own event loop; asyncpg connections are bound to
    # the loop that opened them, so drop pooled connections after every test.
    yield
    await dispose_engine()
