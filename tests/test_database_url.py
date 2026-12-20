import pytest

from app.db.session import to_async_database_url


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgresql://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        ("postgres://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
        (
            "postgresql+asyncpg://u:p@localhost:5434/db",
            "postgresql+asyncpg://u:p@localhost:5434/db",
        ),
    ],
)
def test_to_async_database_url(given, expected):
    assert to_async_database_url(given) == expected
