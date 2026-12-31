"""What holds for every test run: telemetry stays on this machine.

managed by template-core (tests/conftest.py is yours). pytest loads this file before Logfire's
pytest plugin starts and before any test, in each xdist worker too.

The db stack's fixtures: a migrated database per test worker, rolled-back sessions per test. Tests
using these need this checkout's Postgres: mark them ``integration``. Each xdist worker of each run
gets its own database, created on ``DATABASE_URL``'s server and migrated by Alembic (so every run
also proves the migrations), and dropped afterwards; each test's writes are rolled back.
"""

import os
import secrets
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions import observability

# Export off (docs/template/python.md), whatever the environment and the code say: in it, so that it
# holds for libraries that export by themselves and for the processes a test starts. The app reads
# its variable in any case, so each spelling is set.
# ruff: ignore[banned-api] written for them, not read
os.environ.update(
    observability.LOCAL_ONLY
    | {
        name: "false"
        for name in (*os.environ, observability.VARIABLE)
        if name.upper() == observability.VARIABLE
    }
)

from review_sessions.migrations import reset as db_reset
from review_sessions.modules.common.adapters import db
from review_sessions.modules.common.adapters.db import (
    DatabaseSettings,
    make_engine,
)

PYPROJECT = Path(__file__).parent / "pyproject.toml"
__all__ = ["alembic_config", "db_reset", "scratch_database"]  # what the db tests import from here


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Turn off Logfire's own pytest plugin, as ``--no-logfire`` does: it would send the run."""
    config.option.no_logfire = True


def pytest_report_header(config: pytest.Config) -> list[str]:
    """Say why ``--logfire`` does nothing."""
    asked = config.getoption("--logfire", default=False)
    return ["--logfire: off, tests never send telemetry (docs/template/python.md)"] if asked else []


# The databases that killed runs left: named as below, and no session is in one, nor is the session
# that made it still there (its application_name is the database name's first 21 characters).
LEFT_BEHIND = text("""
    SELECT datname FROM pg_database
    WHERE datname ~ '^test_[0-9a-f]{16}_' AND pg_get_userbyid(datdba) = current_user
    AND NOT EXISTS (
        SELECT FROM pg_stat_activity AS session
        WHERE session.application_name = left(pg_database.datname, 21)
        OR session.datname = pg_database.datname
    )
""")


@contextmanager
def scratch_database(label: str) -> Iterator[str]:
    """A new, empty database on ``DATABASE_URL``'s server, dropped afterwards.

    Its name is new each time and ends in ``label``, so no two tests, workers or runs share one.
    First it drops those that killed runs left, never one in use: its maker's session says so, so a
    server that ends idle sessions, or a pooler in between, would let another run drop it.

    Yields:
        Its SQLAlchemy URL.
    """
    server = make_url(DatabaseSettings().sqlalchemy_url)
    owner = f"test_{secrets.token_hex(8)}"
    name = f"{owner}_{label}".encode()[:63].decode(errors="ignore")  # Postgres's limit, in bytes
    admin = create_engine(
        server,
        isolation_level="AUTOCOMMIT",
        hide_parameters=True,
        connect_args={"application_name": owner},
    )
    try:
        with admin.connect() as connection:  # open all along: it says the database is in use
            quote = connection.dialect.identifier_preparer.quote_identifier
            drop = "DROP DATABASE IF EXISTS {} WITH (FORCE)"
            for left in connection.scalars(LEFT_BEHIND).all():
                connection.exec_driver_sql(drop.format(quote(left)))
            connection.exec_driver_sql(f"CREATE DATABASE {quote(name)}")
            try:
                yield server.set(database=name).render_as_string(hide_password=False)
            finally:
                connection.exec_driver_sql(drop.format(quote(name)))
    finally:
        admin.dispose()


def alembic_config(url: str) -> Config:
    """Alembic's config (pyproject.toml's ``[tool.alembic]``) aimed at ``url``.

    Returns:
        The config; pass it to ``alembic.command``.
    """
    config = Config(toml_file=str(PYPROJECT))
    config.attributes["url"] = url
    return config


@pytest.fixture
def no_database_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No ``DATABASE_URL``, in any case, and an empty directory in place of /run/secrets.

    It returns the directory. Both hold in the processes a test starts too: Python imports
    ``sitecustomize`` first.
    """
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    # ruff: ignore[banned-api] the settings match a variable in any case: remove each spelling
    for name in [name for name in os.environ if name.lower() == "database_url"]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(db, "SECRETS_DIR", secrets, raising=False)  # an older db.py has none
    (tmp_path / "sitecustomize.py").write_text(
        f"import pathlib, {db.__name__} as db\ndb.SECRETS_DIR = pathlib.Path({str(secrets)!r})\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
    return secrets


@pytest.fixture(scope="session")
def database_url(worker_id: str) -> Iterator[str]:
    """This worker's database, migrated to every head: its SQLAlchemy URL."""
    with scratch_database(f"app_{worker_id}") as url:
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
