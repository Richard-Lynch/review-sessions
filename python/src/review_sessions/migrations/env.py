"""Alembic's environment: every module's rows, on the same psycopg 3 driver as the app.

managed by template-core. The database is ``DATABASE_URL``, or the URL a caller hands Alembic's
config as ``attributes["url"]`` (the tests' own databases).
"""

import importlib
import importlib.util
import pkgutil

from alembic import context
from sqlalchemy import create_engine, pool

import review_sessions.modules
from review_sessions.modules.common.adapters.db import (
    Base,
    DatabaseSettings,
    database_url,
)


def import_rows() -> None:
    """Import each module's ``adapters.db``, so its rows are on ``Base.metadata``."""
    for module in pkgutil.iter_modules(review_sessions.modules.__path__):
        name = f"review_sessions.modules.{module.name}.adapters.db"
        if importlib.util.find_spec(name) is not None:
            importlib.import_module(name)


def include_name(name: str | None, type_: str, _parent: object) -> bool:
    """Leave tables another tool migrates (a ``procrastinate_`` queue, say) to that tool.

    Returns:
        False for a table this app's metadata does not own.
    """
    return not (type_ == "table" and name is not None and name.startswith("procrastinate_"))


def url() -> str:
    """The SQLAlchemy URL to migrate.

    Returns:
        The caller's ``attributes["url"]``, else ``DATABASE_URL``'s.
    """
    given = context.config.attributes.get("url")
    return given if isinstance(given, str) else database_url(str(DatabaseSettings().database_url))


def run_offline() -> None:
    """Emit the SQL without connecting (``alembic upgrade --sql``)."""
    context.configure(
        url=url(),
        target_metadata=Base.metadata,
        literal_binds=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    """Migrate the database (a sync engine: Alembic runs outside the app's event loop)."""
    engine = create_engine(url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            compare_server_default=True,
            include_name=include_name,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


import_rows()
if context.is_offline_mode():
    run_offline()
else:
    run_online()
