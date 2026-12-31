# Seeded by template-core: yours.
"""Postgres through SQLAlchemy (async, psycopg 3): the base for rows, the engine and the sessions.

A module's repository (its ``adapters/db.py``) maps rows to its domain models and takes a session
factory; ``sessions()`` is the process-wide one. Alembic autogenerates from ``Base.metadata``.
"""

import functools
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from psycopg.conninfo import conninfo_to_dict
from pydantic import Field, PostgresDsn
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SecretsSettingsSource,
    SettingsConfigDict,
)
from sqlalchemy import URL, DateTime, MetaData, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, MappedAsDataclass
from sqlalchemy.types import TypeEngine

# Constraint names Alembic can drop again: the same name in every database.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
SECRETS_DIR = Path("/run/secrets")  # where Docker mounts a service's secrets, a file for each


class Base(MappedAsDataclass, DeclarativeBase):
    """Base class for ORM rows. Every module's rows share its metadata (one Alembic history).

    ``MappedAsDataclass`` gives each row a typed ``__init__``, so the type checker checks every
    constructor call. Mark the primary key and server-side defaults ``init=False``.
    """

    metadata: ClassVar[MetaData] = MetaData(naming_convention=NAMING_CONVENTION)
    # Every timestamp is timezone-aware (timestamptz).
    type_annotation_map: ClassVar[Mapping[object, TypeEngine[datetime]]] = {
        datetime: DateTime(timezone=True)
    }


class DatabaseSettings(BaseSettings):
    """Where Postgres is: ``DATABASE_URL`` (compose.yaml sets it; db/.env.example says how).

    Without the variable, the file of that name in ``SECRETS_DIR``. It has no default, so nothing
    connects to a database nobody named.
    """

    model_config = SettingsConfigDict(
        frozen=True,
        extra="ignore",
        # The input would be the address with its password, printed when it is invalid.
        hide_input_in_errors=True,
        # What an error calls these settings: both ways to give the address.
        title=f"variable DATABASE_URL or file {SECRETS_DIR / 'DATABASE_URL'}, for DatabaseSettings",
    )

    # The alias is the name errors show, and the file's; the repr would show the password.
    database_url: PostgresDsn = Field(validation_alias="DATABASE_URL", repr=False)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,  # warns if there is no directory
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """The secret files, only when the variable is not set and the directory exists.

        Returns:
            The sources, the first to have a value winning.
        """
        del file_secret_settings
        sources = (init_settings, env_settings, dotenv_settings)
        if "DATABASE_URL" in env_settings() or not SECRETS_DIR.is_dir():
            return sources
        return (*sources, SecretsSettingsSource(settings_cls, SECRETS_DIR, case_sensitive=True))

    @property
    def sqlalchemy_url(self) -> str:
        """The URL with SQLAlchemy's driver: psycopg 3, async or not."""
        return database_url(str(self.database_url))


def database_url(libpq_url: str) -> str:
    """``libpq_url`` (``postgresql://...``) as SQLAlchemy names psycopg 3 (``postgresql+psycopg``).

    Returns:
        The SQLAlchemy URL.

    Raises:
        ValueError: SQLAlchemy or libpq (the job queue's reader) can't read it, or they read
            different passwords. The address and the reason stay out of the error, since the reason
            can quote the password.
    """
    url = libpq_url.replace("postgresql://", "postgresql+psycopg://", 1)
    with suppress(Exception):  # reads it as each will, and connects to nothing
        engine = make_engine(url)
        _, ours = engine.dialect.create_connect_args(engine.url)
        libpqs = conninfo_to_dict(url.replace("+psycopg", "", 1))
        if ours.get("password") == libpqs.get("password"):
            return url
    msg = (
        "DATABASE_URL is not an address this app can use: write "
        "postgresql://user:password@host/name, with the password percent-encoded"
    )
    raise ValueError(msg)


def app_database_url() -> URL:
    """The app's database, for code that needs its address, not ``sessions()``.

    A connection of its own, say, or the host's name for a message.

    Returns:
        The checked address: ``create_engine`` and ``make_engine`` take it. Printed, its password is
        ``***``, unless it is in the query (``?password=``).
    """
    return make_url(DatabaseSettings().sqlalchemy_url)


def make_engine(url: str | URL) -> AsyncEngine:
    """An async engine for ``url`` (a SQLAlchemy URL); connections are checked before use.

    ``hide_parameters`` keeps a statement's values out of SQLAlchemy's errors and logs. Postgres's
    own message can still quote one (docs/template/db.md).

    Returns:
        The engine; it connects on first use.
    """
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Sessions on an ``engine`` of your own, as ``sessions()`` makes them on the app's.

    Returns:
        The session factory.
    """
    return async_sessionmaker(engine, expire_on_commit=False)


class AppSessions(async_sessionmaker[AsyncSession]):
    """Sessions on one engine, made from ``DATABASE_URL`` when first needed.

    So wiring the modules (a command's ``--help``) needs no database.
    """

    def bind_engine(self) -> None:
        """Make the engine, not yet connected, unless ``configure(bind=...)`` gave one.

        ``main.py`` calls it at startup: a missing or unusable address stops the server.
        """
        if self.kw["bind"] is None:
            self.configure(bind=make_engine(app_database_url()))

    def __call__(self, **options: object) -> AsyncSession:
        """A new session."""
        self.bind_engine()
        return super().__call__(**options)


@functools.cache
def sessions() -> AppSessions:
    """The process-wide session factory; its sessions keep their attributes after a commit.

    Returns:
        The session factory every repository of the running app shares.
    """
    return AppSessions(expire_on_commit=False)


@asynccontextmanager
async def transaction(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    """A session in a transaction: committed when the block succeeds, rolled back if it raises.

    Yields:
        The session.
    """
    async with factory() as session, session.begin():
        yield session
