"""The db stack's fixtures: a migrated database per test worker, rolled-back sessions per test.

managed by template-core (tests/conftest.py is yours). Tests using these need this checkout's
Postgres: mark them ``integration``. Each xdist worker gets its own database, created from
``DATABASE_URL``'s server and migrated by Alembic (so every run also proves the migrations), and
dropped afterwards; each test's writes are rolled back.
"""

from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.migrations import reset as db_reset
from review_sessions.modules.common.adapters.db import (
    DatabaseSettings,
    make_engine,
)

PYPROJECT = Path(__file__).parent / "pyproject.toml"
__all__ = ["alembic_config", "db_reset", "scratch_database"]  # what the db tests import from here


@contextmanager
def scratch_database(name: str) -> Iterator[str]:
    """A new, empty database ``name`` on ``DATABASE_URL``'s server, dropped afterwards.

    Yields:
        Its SQLAlchemy URL.
    """
    server = make_url(DatabaseSettings().sqlalchemy_url)
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    drop = text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    try:
        with admin.connect() as connection:
            connection.execute(drop)
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        yield server.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(drop)
        admin.dispose()


def alembic_config(url: str) -> Config:
    """Alembic's config (pyproject.toml's ``[tool.alembic]``) aimed at ``url``.

    Returns:
        The config; pass it to ``alembic.command``.
    """
    config = Config(toml_file=str(PYPROJECT))
    config.attributes["url"] = url
    return config


@pytest.fixture(scope="session")
def database_url(worker_id: str) -> Iterator[str]:
    """This worker's database, migrated to every head: its SQLAlchemy URL."""
    name = f"{make_url(DatabaseSettings().sqlalchemy_url).database}_test_{worker_id}"
    with scratch_database(name) as url:
        command.upgrade(alembic_config(url), "heads")
        yield url


@pytest.fixture
async def db_sessions(database_url: str) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    """Sessions inside one transaction, rolled back after the test: commits become savepoints."""
    engine = make_engine(database_url)
    async with engine.connect() as connection:
        outer = await connection.begin()
        yield async_sessionmaker(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        await outer.rollback()
    await engine.dispose()
