"""Postgres through SQLAlchemy (async, psycopg 3): the base for rows, the engine and the sessions.

A module's repository (its ``adapters/db.py``) maps rows to its domain models and takes a session
factory; ``sessions()`` is the process-wide one. Alembic autogenerates from ``Base.metadata``.
"""

import functools
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import ClassVar

from pydantic import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import DateTime, MetaData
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
    """Where Postgres is: ``DATABASE_URL`` (compose.yaml sets it; db/.env.example says how)."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    database_url: PostgresDsn = PostgresDsn("postgresql://app:app@db:5432/app")

    @property
    def sqlalchemy_url(self) -> str:
        """The URL with SQLAlchemy's driver: psycopg 3, async or not."""
        return database_url(str(self.database_url))


def database_url(libpq_url: str) -> str:
    """``libpq_url`` (``postgresql://...``) as SQLAlchemy names psycopg 3 (``postgresql+psycopg``).

    Returns:
        The SQLAlchemy URL.
    """
    return libpq_url.replace("postgresql://", "postgresql+psycopg://", 1)


def make_engine(url: str) -> AsyncEngine:
    """An async engine for ``url`` (a SQLAlchemy URL); connections are checked before use.

    Returns:
        The engine; it connects on first use.
    """
    return create_async_engine(url, pool_pre_ping=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Sessions on ``engine`` that keep their loaded attributes after a commit.

    Returns:
        The session factory.
    """
    return async_sessionmaker(engine, expire_on_commit=False)


@functools.cache
def sessions() -> async_sessionmaker[AsyncSession]:
    """The process-wide session factory, on one engine built from ``DATABASE_URL`` on first use.

    Returns:
        The session factory every repository of the running app shares.
    """
    return make_session_factory(make_engine(DatabaseSettings().sqlalchemy_url))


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
