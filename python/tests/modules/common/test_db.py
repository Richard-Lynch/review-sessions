# Seeded by template-core: yours.
"""The db plumbing: URLs, the shared session factory, and a transaction against Postgres."""

import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.migrations import reset as db_reset
from review_sessions.modules.common.adapters import db
from review_sessions.modules.common.adapters.db import (
    DatabaseSettings,
    database_url,
    make_engine,
    sessions,
    transaction,
)

PACKAGE = "review_sessions"
# What every entry point says without DATABASE_URL, before it knows of any database to reach.
MISSING = "DATABASE_URL\n  Field required"
UNUSABLE = "DATABASE_URL is not an address this app can use"
PRIVATE = "made-up"
# An adapters/db.py from before the setting was required is yours to change: these tests then wait.
required = pytest.mark.skipif(
    not DatabaseSettings.model_fields["database_url"].is_required(),
    reason="adapters/db.py has a default database_url: docs/template/db.md says why not to",
)
from_file = pytest.mark.skipif(
    not hasattr(db, "SECRETS_DIR"),
    reason="adapters/db.py reads DATABASE_URL only from the environment (docs/template/db.md)",
)


def run(*command: str) -> subprocess.CompletedProcess[str]:
    """One of the venv's commands in a new process, as a deployment starts it."""
    script = str(Path(sys.executable).with_name(command[0]))
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] this app's own
        [script, *command[1:]], capture_output=True, text=True, timeout=60, check=False
    )


def test_the_url_names_psycopg() -> None:
    assert database_url("postgresql://u:p@h:5432/d") == "postgresql+psycopg://u:p@h:5432/d"


@pytest.mark.parametrize(
    "address",
    [
        "u:p%40%2F%25%23@h/d",
        "me%40corp%2C%23:12#p@[::1]:5432/d%40x",
        "u:p@localhost/d?host=/var/run/postgresql",
        "u:p@h/d?sslmode=require&connect_timeout=5&application_name=a@b&options=-csearch_path%3Dx",
        "h/d",
        "u:a%2Bb+c@h/d",
        "h/d?user=u&password=p%2Bq",
        "u:p@h/d?password=q",
        "u:p@h?application_name=a@b",
        "u:p@h/d@x",
        "u,p:p@h/d",
        "u:p@h1,h2/d",
        "u:p@localhost/d?host=h1,h2&port=1,2",
        "u:p@localhost/d?host=h1:1&host=h2:2",
    ],
)
def test_a_usable_address_is_only_renamed(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    for scheme in ("postgresql", "postgresql+psycopg"):
        monkeypatch.setenv("DATABASE_URL", f"{scheme}://{address}")
        assert DatabaseSettings().sqlalchemy_url == f"postgresql+psycopg://{address}"


def test_settings_read_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@elsewhere:5432/d")
    assert DatabaseSettings().sqlalchemy_url == "postgresql+psycopg://u:p@elsewhere:5432/d"


def test_one_session_factory_per_process() -> None:
    assert sessions() is sessions()


@pytest.fixture
def fresh_sessions() -> Iterator[None]:
    """``sessions()`` as in a new process, here and for the next test."""
    sessions.cache_clear()
    yield
    sessions.cache_clear()


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_sessions")
async def test_the_app_s_sessions_can_be_configured() -> None:
    engine = make_engine("postgresql+psycopg://u:p@elsewhere/d")
    sessions().configure(bind=engine, autoflush=False)
    async with sessions()() as one, sessions().begin() as two:
        assert one.bind is two.bind is engine
        assert one.autoflush is two.autoflush is False


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_sessions")
async def test_one_engine_until_the_cache_is_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    async with sessions()() as one, sessions().begin() as two:
        assert one.bind is two.bind
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@elsewhere/d")
    sessions.cache_clear()
    async with sessions()() as after:
        assert after.get_bind().engine.url.host == "elsewhere"


SESSION = f"from {PACKAGE}.modules.common.adapters import db; make = db.sessions(); make()"
# In an app that got the db stack later, main.py has no such line yet: the server needs no database
# until the app has a revision, and tests/test_migrations.py then fails without the line.
MAIN = Path(db.__file__).parents[3] / "main.py"
UVICORN = ("uvicorn", f"{PACKAGE}.main:app", "--port", "0")
SERVER = [UVICORN] if "bind_engine()" in MAIN.read_text() else []


@required
@pytest.mark.slow
@pytest.mark.parametrize(
    ("url", "error"),
    [
        (f"postgres://u:{PRIVATE}@a/d", UNUSABLE),
        (f"postgresql://u:{PRIVATE}@a:1,u:{PRIVATE}@b:2/d", UNUSABLE),
        (f"postgresql://u:{PRIVATE}%xx@a/d", UNUSABLE),
        (f"postgresql://u:{PRIVATE}%00@a/d", UNUSABLE),
        (f"postgresql://u:{PRIVATE}@a/d?port=x", UNUSABLE),
        (f"postgresql://u:1/{PRIVATE}@a/d", UNUSABLE),
        (f"postgresql://u:p/{PRIVATE}@a/d", "Input should be a valid URL"),
        (f"postgresql://u:{PRIVATE}@a:port/d", "Input should be a valid URL"),
    ],
    ids=["scheme", "two-hosts", "percent", "zero-byte", "query", "digit-slash", "slash", "port"],
)
def test_an_unusable_database_url_is_named_and_not_shown(
    monkeypatch: pytest.MonkeyPatch, url: str, error: str
) -> None:
    assert len(url) < 50  # pydantic cuts a longer one in the middle: that would hide it too
    monkeypatch.setenv("DATABASE_URL", url)
    for started in (
        *(run(*server) for server in SERVER),
        run("alembic", "current"),
        run("python", "-c", SESSION),
    ):
        assert started.returncode != 0
        assert "DATABASE_URL" in started.stderr
        assert error in started.stderr
        assert PRIVATE not in started.stdout + started.stderr


@pytest.mark.slow
def test_a_missing_driver_is_not_a_bad_address() -> None:
    opened = run("python", "-c", f"import sys; sys.modules['psycopg'] = None; {SESSION}")
    assert re.search("ModuleNotFoundError: .*psycopg", opened.stderr)
    assert UNUSABLE not in opened.stderr


@required
def test_no_spelling_of_the_variable_is_left(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("database_url", "postgresql://u:p@elsewhere/d")
    assert DatabaseSettings().sqlalchemy_url == "postgresql+psycopg://u:p@elsewhere/d"
    request.getfixturevalue("no_database_url")
    with pytest.raises(ValidationError, match=MISSING):
        DatabaseSettings()


@required
@pytest.mark.usefixtures("no_database_url")
def test_migrations_need_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match=MISSING):
        command.current(Config(toml_file="pyproject.toml"))
    monkeypatch.setattr(db_reset, "reset", lambda *_args: pytest.fail("it had a database"))
    with pytest.raises(ValidationError, match=MISSING):
        db_reset.main()


@required
@pytest.mark.slow
@pytest.mark.usefixtures("no_database_url")
def test_a_session_needs_database_url() -> None:
    opened = run("python", "-c", SESSION)
    assert opened.returncode == 1
    assert "make()" in opened.stderr  # not where the modules are wired
    assert "DATABASE_URL\n  Field required" in opened.stderr


@from_file
def test_a_secret_file_gives_the_address(
    no_database_url: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (no_database_url / "OTHER").write_text("not this one")
    (no_database_url / "DATABASE_URL").write_text("postgresql://u:p@from-file/d\n")
    assert DatabaseSettings().sqlalchemy_url == "postgresql+psycopg://u:p@from-file/d"
    reset: list[str] = []
    monkeypatch.setattr(db_reset, "reset", lambda url, _config: reset.append(url))
    db_reset.main()
    assert reset == ["postgresql+psycopg://u:p@from-file/d"]


@from_file
def test_the_variable_wins_and_the_file_is_not_read(
    no_database_url: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (no_database_url / "DATABASE_URL").write_bytes(b"\xff")  # reading it fails, even for root
    with pytest.raises(SettingsError, match="database_url"):
        DatabaseSettings()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@elsewhere/d")
    assert DatabaseSettings().sqlalchemy_url == "postgresql+psycopg://u:p@elsewhere/d"
    monkeypatch.setenv("DATABASE_URL", "")
    with pytest.raises(ValidationError, match="input is empty"):
        DatabaseSettings()


@from_file
@pytest.mark.parametrize("files", [None, [], ["database_url", "OTHER"]])
def test_without_either_the_error_names_both(
    no_database_url: Path, files: list[str] | None
) -> None:
    for name in files or []:
        (no_database_url / name).write_text("postgresql://u:p@h/d")
    if files is None:
        no_database_url.rmdir()
    both = "variable DATABASE_URL or file /run/secrets/DATABASE_URL, for DatabaseSettings"
    with pytest.raises(ValidationError, match=f"{both}\n{MISSING}"):
        DatabaseSettings()


@from_file
@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("\n", "file /run/secrets/DATABASE_URL, .*\nDATABASE_URL\n.*input is empty"),
        (f"postgresql://u:p/{PRIVATE}@a/d", "DATABASE_URL\n  Input should be a valid URL"),
        (f"postgres://u:{PRIVATE}@a/d", UNUSABLE),
    ],
    ids=["empty", "slash", "scheme"],
)
def test_an_unusable_file_is_named_and_not_shown(
    no_database_url: Path, content: str, error: str
) -> None:
    (no_database_url / "DATABASE_URL").write_text(content)
    with pytest.raises(ValueError, match=error) as caught:
        _ = DatabaseSettings().sqlalchemy_url
    assert PRIVATE not in str(caught.value)


@from_file
def test_project_code_gets_the_address_without_showing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{PRIVATE}@h:5432/d")
    url = vars(db)["app_database_url"]()  # by name: an older adapters/db.py has none
    assert (url.host, url.password) == ("h", PRIVATE)
    assert make_engine(url).url == url
    assert PRIVATE not in f"{url} {url!r} {DatabaseSettings()} {DatabaseSettings()!r}"


# Each prints the database it reached: the server's sessions, then the worker's queue.
REACHED = [
    f"""
import asyncio
from sqlalchemy import text
from {PACKAGE}.main import app
from {PACKAGE}.modules.common.adapters.db import sessions

async def main():
    async with app.router.lifespan_context(app), sessions()() as session:
        print(await session.scalar(text("select current_database()")))

asyncio.run(main())
""",
]


@from_file
@pytest.mark.integration
@pytest.mark.slow
def test_a_secret_file_reaches_postgres(database_url: str, no_database_url: Path) -> None:
    address = database_url.replace("+psycopg", "", 1)
    (no_database_url / "DATABASE_URL").write_text(f"{address}\n")
    migrations = run("alembic", "current")
    assert migrations.returncode == 0, migrations.stderr
    for code in REACHED:
        reached = run("python", "-c", code)
        assert address.rpartition("/")[2] in reached.stdout, reached.stderr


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


@pytest.mark.anyio
@pytest.mark.integration
async def test_an_error_hides_the_statements_values(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    value = "made-up"  # short: pydantic would cut a long address in the middle
    async with db_sessions() as session:
        with pytest.raises(ProgrammingError, match="no_such_table") as caught:
            await session.execute(text("select :value from no_such_table"), {"value": value})
    assert value not in str(caught.value)
