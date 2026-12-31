"""``make db-reset``: this checkout's database emptied, then migrated to every head.

managed by template-core. It drops the ``public`` schema rather than migrating down: a revision
that is gone (an example turned off) or that cannot be undone (procrastinate's) would stop a
downgrade. Development only: it refuses a database that is not the devcontainer's ``db`` service.
"""

import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text

from review_sessions.modules.common.adapters.db import (
    DatabaseSettings,
)

DEV_HOST = "db"  # compose.yaml's db service: never a shared or production database


def reset(url: str, config: Config) -> None:
    """Drop and recreate the ``public`` schema of ``url`` (a SQLAlchemy URL), then upgrade it.

    Raises:
        SystemExit: ``url`` is not on this checkout's ``db`` service.
    """
    if make_url(url).host != DEV_HOST:
        msg = f"db-reset: {make_url(url).host} is not this checkout's `{DEV_HOST}`; nothing done"
        raise SystemExit(msg)
    engine = create_engine(url, hide_parameters=True)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    config.attributes["url"] = url
    command.upgrade(config, "heads")


def main() -> None:
    """``python -m review_sessions.migrations.reset``, from python/ (beside pyproject.toml)."""
    reset(DatabaseSettings().sqlalchemy_url, Config(toml_file="pyproject.toml"))
    done = "db-reset: emptied and migrated to every head"
    print(done, file=sys.stderr)  # ruff: ignore[print] the command's output


if __name__ == "__main__":
    main()
