"""Alembic's environment: every module's rows, on the same psycopg 3 driver as the app.

managed by template-core. The database is ``DATABASE_URL``, or the URL a caller hands Alembic's
config as ``attributes["url"]`` (the tests' own databases).
"""

import importlib
import importlib.util
import pkgutil
import sys

from alembic import context
from sqlalchemy import Connection, create_engine, inspect, pool, text
from sqlalchemy.exc import DBAPIError

import review_sessions.modules
from review_sessions.modules.common.adapters.db import (
    Base,
    DatabaseSettings,
    database_url,
)

# versions/hello_0001_echoes.py, the hello example's only revision, and its table's columns.
EXAMPLE = "hello0001"
TABLE = "hello_echoes"
EXAMPLE_COLUMNS = {"id", "text", "received_at"}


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


def retire_example(connection: Connection) -> str:
    """Take the hello example out of a database that ran its migration, once its file is gone.

    ``make example-off`` deletes the revision, and Alembic stops at a database stamped with one it
    can't find. The stamp also says whose ``hello_echoes`` is: without it, nothing is dropped. The
    table stays too if its columns are no longer the example's, or if something depends on it. The
    template's, like this file: there is nothing to delete later.

    Returns:
        What it did, for whoever migrates; empty if there was nothing to do.
    """
    if any(revision.revision == EXAMPLE for revision in context.script.walk_revisions()):
        return ""
    database = inspect(connection)
    if not database.has_table("alembic_version"):
        return ""
    stamp = text("DELETE FROM alembic_version WHERE version_num = :example")
    if not connection.execute(stamp, {"example": EXAMPLE}).rowcount:
        return ""
    done = f"the hello example is off: removed its revision {EXAMPLE} from this database"
    return f"{done}, {drop_example_table(connection)}" if database.has_table(TABLE) else done


def drop_example_table(connection: Connection) -> str:
    """Drop ``hello_echoes``, unless its columns changed or something depends on it.

    Returns:
        Which of these it was.
    """
    columns = {column["name"] for column in inspect(connection).get_columns(TABLE)}
    if columns != EXAMPLE_COLUMNS:
        return "kept its table hello_echoes: the columns are not the example's any more"
    rows = connection.scalar(text("SELECT count(*) FROM hello_echoes"))
    try:
        with connection.begin_nested():  # a failure undoes this alone, not the upgrade
            connection.execute(text("DROP TABLE hello_echoes"))
    except DBAPIError as error:
        why = str(error.orig).partition("\nHINT")[0]  # Postgres's hint is to drop yours too
        return f"kept its table hello_echoes: drop it once nothing needs it. {why}"
    return f"dropped its table hello_echoes (rows: {rows})"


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
    engine = create_engine(url(), poolclass=pool.NullPool, hide_parameters=True)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            compare_server_default=True,
            include_name=include_name,
        )
        done = ""
        with context.begin_transaction():
            # upgrade, downgrade and stamp: `current` and `check` change nothing
            if "destination_rev" in context.get_context().opts:
                done = retire_example(connection)
            context.run_migrations()
        if done:
            print(done, file=sys.stderr)  # ruff: ignore[print] Alembic's log shows nowhere
    engine.dispose()


import_rows()
if context.is_offline_mode():
    run_offline()
else:
    run_online()
