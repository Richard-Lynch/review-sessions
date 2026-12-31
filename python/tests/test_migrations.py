"""The migrations, round trip: up to every head, nothing left to autogenerate, down, up again.

managed by template-core (the db stack). `alembic check` fails here when a row changed with no
revision for it: `make db-revision MSG="what changed"` writes one. Down means this app's branches:
another tool's (procrastinate's queue) may not be reversible. The last test is the server's: it
does not start without ``DATABASE_URL``.
"""

import re
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, make_url, text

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


def without_revisions(config: Config, empty: Path) -> Config:
    """``config`` as in an app that has no revision yet: its versions are in ``empty``.

    Returns:
        The same config.
    """
    config.set_main_option("path_separator", "os")  # beside an option set here, not pyproject's
    config.set_main_option("version_locations", str(empty))
    return config


@pytest.mark.parametrize("revisions", ["this app's", "none"])
def test_the_migrations_render_as_sql(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, revisions: str
) -> None:
    """Offline (`alembic upgrade --sql`): the SQL a DBA can review, no connection.

    Every revision is in it. An app without one yet has only an empty transaction to show.
    """
    config = alembic_config("postgresql+psycopg://offline/app")
    if revisions == "none":
        without_revisions(config, tmp_path)
    command.upgrade(config, "heads", sql=True)
    sql = capsys.readouterr().out
    assert "COMMIT;" in sql
    rendered = [rev.revision for rev in ScriptDirectory.from_config(config).walk_revisions()]
    assert [revision for revision in rendered if f"'{revision}'" not in sql] == []
    assert ("alembic_version" in sql) == bool(rendered)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("since", "said"),
    [
        ("INSERT INTO hello_echoes VALUES (1)", r"dropped its table hello_echoes \(rows: 1\)"),
        ("ALTER TABLE hello_echoes ADD mine int", "kept its table hello_echoes: the columns .*"),
        (
            "CREATE TABLE mine (echo int REFERENCES hello_echoes)",
            "kept its table hello_echoes: .* on table mine depends on table hello_echoes",
        ),
        ("DELETE FROM alembic_version", ""),
    ],
    ids=["the example's", "changed since", "depended on", "not stamped"],
)
def test_an_upgrade_removes_the_example_s_table_only(
    worker_id: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], since: str, said: str
) -> None:
    """After `make example-off`, in a database that ran the example's migration (env.py)."""
    with scratch_database(f"example_{worker_id}") as url:
        config = without_revisions(alembic_config(url), tmp_path)
        command.upgrade(config, "heads")
        engine = create_engine(url, hide_parameters=True)
        example = "id int PRIMARY KEY, text text, received_at timestamptz"
        with engine.begin() as connection:
            connection.execute(text(f"CREATE TABLE hello_echoes ({example})"))
            connection.execute(text("INSERT INTO alembic_version VALUES ('hello0001')"))
            connection.execute(text(since))
        command.upgrade(config, "heads")
        told = capsys.readouterr()
        with engine.connect() as connection:
            assert inspect(connection).has_table("hello_echoes") == (not said.startswith("dropped"))
            assert connection.scalars(text("SELECT version_num FROM alembic_version")).all() == []
        engine.dispose()
        assert re.fullmatch(said and f"(?s).*removed its revision hello0001 .*{said}\n", told.err)


@pytest.mark.integration
def test_a_scratch_database_is_never_another_run_s() -> None:
    """Two of one label at once are two; a killed run's goes, one in use stays."""
    names = text("SELECT datname FROM pg_database")
    with scratch_database("é" * 63) as one, scratch_database("é" * 63) as two:
        engine = create_engine(one, isolation_level="AUTOCOMMIT", hide_parameters=True)
        killed = f'test_{secrets.token_hex(8)}_a"b:c%d'
        with engine.connect() as connection:
            quoted = connection.dialect.identifier_preparer.quote_identifier(killed)
            connection.exec_driver_sql(f"CREATE DATABASE {quoted}")
        engine.dispose()  # and nobody is connected to `one`, as between two tests
        with scratch_database("next") as url:
            engine = create_engine(url, hide_parameters=True)
            with engine.connect() as connection:
                there = set(connection.scalars(names))
            engine.dispose()
    assert killed not in there
    assert {make_url(one).database, make_url(two).database} < there
    assert one != two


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


@pytest.mark.slow
@pytest.mark.skipif(
    not db_reset.DatabaseSettings.model_fields["database_url"].is_required(),
    reason="common/adapters/db.py has a default database_url: docs/template/db.md says why not to",
)
@pytest.mark.usefixtures("no_database_url")
def test_the_server_does_not_start_without_database_url() -> None:
    """If it starts, ``main.py`` lacks the line docs/template/db.md gives ("DATABASE_URL")."""
    revisions = ScriptDirectory.from_config(alembic_config("unused")).walk_revisions()
    if all(OTHER_TOOLS & rev.branch_labels for rev in revisions):
        pytest.skip("no revision yet: this app keeps nothing in Postgres")
    uvicorn = Path(sys.executable).with_name("uvicorn")
    app = f"{db_reset.__name__.partition('.')[0]}.main:app"
    server = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] this app's own
        [uvicorn, app, "--port", "0"], capture_output=True, text=True, timeout=60, check=False
    )
    assert server.returncode != 0
    assert re.search(r"(?i)database_url\n  field required", server.stderr)
