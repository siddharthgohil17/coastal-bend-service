import pytest
from sqlalchemy import text

from app.db.session import get_engine


@pytest.mark.asyncio
async def test_database_connection():
    async with get_engine().connect() as connection:
        result = await connection.execute(text("SELECT 1"))
        value = result.scalar_one()

    assert value == 1
