"""The migrations, round trip: up to every head, nothing left to autogenerate, down, up again.

managed by template-core (the db stack). `alembic check` fails here when a row changed with no
revision for it: `make db-revision MSG="what changed"` writes one. Down means this app's branches:
another tool's (procrastinate's queue) may not be reversible.
"""

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from conftest import alembic_config, db_reset, scratch_database

OTHER_TOOLS = {"procrastinate"}


def own_branches(config: Config) -> list[str]:
    """The branch labels of this app's revisions (the project's, an example's).

    Returns:
        The labels, sorted.
    """
    revisions = ScriptDirectory.from_config(config).walk_revisions()
    return sorted({label for rev in revisions for label in rev.branch_labels} - OTHER_TOOLS)


@pytest.mark.integration
def test_migrations_round_trip(worker_id: str) -> None:
    with scratch_database(f"migrations_{worker_id}") as url:
        config = alembic_config(url)
        command.upgrade(config, "heads")
        command.check(config)
        for branch in own_branches(config):
            command.downgrade(config, f"{branch}@base")
        command.upgrade(config, "heads")
        command.check(config)


def test_the_migrations_render_as_sql(capsys: pytest.CaptureFixture[str]) -> None:
    """Offline (`alembic upgrade --sql`): the SQL a DBA can review, no connection."""
    command.upgrade(alembic_config("postgresql+psycopg://offline/app"), "heads", sql=True)
    assert "alembic_version" in capsys.readouterr().out


@pytest.mark.integration
def test_reset_empties_and_migrates(worker_id: str) -> None:
    with scratch_database(f"reset_{worker_id}") as url:
        config = alembic_config(url)
        command.upgrade(config, "heads")
        db_reset.reset(url, config)
        command.check(config)


def test_reset_refuses_a_database_elsewhere() -> None:
    with pytest.raises(SystemExit, match="is not this checkout's"):
        db_reset.reset("postgresql+psycopg://u:p@prod.example:5432/app", alembic_config("unused"))


def test_the_reset_command_resets_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(db_reset, "reset", lambda url, _config: calls.append(url))
    db_reset.main()
    assert calls == [db_reset.DatabaseSettings().sqlalchemy_url]
