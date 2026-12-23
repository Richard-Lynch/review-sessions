"""The db plumbing: URLs, the shared session factory, and a transaction against Postgres."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.common.adapters.db import (
    DatabaseSettings,
    database_url,
    sessions,
    transaction,
)


def test_the_url_names_psycopg() -> None:
    assert database_url("postgresql://u:p@h:5432/d") == "postgresql+psycopg://u:p@h:5432/d"


def test_settings_read_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@elsewhere:5432/d")
    assert DatabaseSettings().sqlalchemy_url == "postgresql+psycopg://u:p@elsewhere:5432/d"


def test_one_session_factory_per_process() -> None:
    assert sessions() is sessions()


@pytest.mark.anyio
@pytest.mark.integration
async def test_a_transaction_commits(db_sessions: async_sessionmaker[AsyncSession]) -> None:
    async with transaction(db_sessions) as session:
        assert await session.scalar(text("select 1")) == 1


@pytest.mark.anyio
@pytest.mark.integration
async def test_a_failed_transaction_rolls_back(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    async def create_then_fail() -> None:
        async with transaction(db_sessions) as session:
            await session.execute(text("create table scratch (x int)"))
            raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError):
        await create_then_fail()
    async with db_sessions() as session:
        assert await session.scalar(text("select to_regclass('scratch')")) is None
