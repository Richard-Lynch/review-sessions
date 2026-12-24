"""Recording each create's retry key, on a database seeded as the revision before it stored them.

Before https://github.com/Richard-Lynch/review-sessions/issues/19 a create's ID was derived from
its creator and retry key, and a retry found the create by deriving the ID again. The upgrade
records, for every create the service made, which session its key made; a session whose ID is
not its key's derivation could never be found that way, so it gets no record, as before.
"""

from collections.abc import Iterator
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from alembic import command
from sqlalchemy import TextClause, create_engine, text
from sqlalchemy.exc import DBAPIError

from conftest import alembic_config, scratch_database
from review_sessions.modules.common.adapters.db import make_engine, make_session_factory
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.application import service as service_module
from review_sessions.modules.sessions.application.service import Service, scoped
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Event,
    RetryKeyReusedError,
    Session,
)
from tests.modules.sessions.fakes import MemorySessions
from tests.modules.sessions.museum import EDITOR, OWNER, READER, TickingClock, question
from tests.modules.sessions.test_lifecycle import built_museum

pytestmark = [pytest.mark.anyio, pytest.mark.integration]

BEFORE = "9b2b58cd468b"  # the last revision at which a create's ID was derived
RECEIPTS = text("SELECT retry_key, sid, digest FROM sessions_creates ORDER BY sid")
VERSION = text("SELECT version_num FROM alembic_version")
STORED = (
    text("SELECT sid, created_at FROM sessions_index ORDER BY sid"),
    text(
        "SELECT sid, version, retry_key, digest, data::text FROM sessions_snapshots"
        " ORDER BY sid, version"
    ),
    text("SELECT sid, position, data::text FROM sessions_events ORDER BY sid, position"),
    text("SELECT sid, retry_key, digest FROM sessions_retries ORDER BY sid, retry_key"),
    text("SELECT sid, actor_id FROM sessions_members ORDER BY sid, actor_id"),
)
TABLES = text(
    "SELECT table_name, column_name FROM information_schema.columns"
    " WHERE table_schema = 'public' AND table_name <> 'alembic_version'"
    " ORDER BY table_name, column_name"
)


def old_derivation(actor: Actor, key: str) -> str:
    """The ID a create by ``actor`` under ``key`` took before the change."""
    return str(uuid5(NAMESPACE_URL, "review-session:" + scoped(actor, key)))


MADE = ["made", "made-v2", "made-hex"]  # an old create per stored receipt form: v3, v2, bare hex

FORMS = {
    "hex": service_module.digest,
    "v2": service_module.fingerprint,
    "v3": lambda data: service_module.typed_input(data).identity,
}


async def created_the_old_way(
    repo: SqlSessions, actor: Actor, key: str, sid: str, form: str = "v3"
) -> str:
    """A create as the service stored it before the change, at ``sid``: its rows, nothing more.

    ``form`` is the receipt it stored: bare hex before
    https://github.com/Richard-Lynch/review-sessions/pull/36, ``v2`` from then, ``v3`` since
    https://github.com/Richard-Lynch/review-sessions/pull/46, which most databases hold.
    """
    content = question()
    session = Session(
        id=sid,
        title=content.title,
        content=content,
        members={actor.id: "owner"},
        history=[Event(actor=actor, at=TickingClock().now(), action="create", version=1)],
    )
    data = ["create", content.model_dump(mode="json")]
    retry = scoped(actor, key)
    await repo.append(service_module.sized(session), retry, FORMS[form](data), create=True)
    return sid


async def seed(url: str) -> dict[str, str]:
    """Every kind of version 1 there is, as the revision before stored them.

    - ``made``, ``made-v2``, ``made-hex``: creates under OWNER and ``k-made``, ``k-made-v2`` and
      ``k-made-hex``, each at the ID its key derives, with a receipt in each stored form;
    - ``odd``: a version 1 that looks created (first event a create, not imported, a plain key)
      at an ID that is not its key's derivation: no retry could ever have found it;
    - ``one``: an import of a one-version package (version 1 under ``"<key>:1"``, as every import
      stores it, since the import adds its own event as a later version);
    - ``many``: an import of a package of several versions (version 1 under ``"<key>:1"``);
    - ``imported``: written directly, a version 1 under a plain key at its key's derivation whose
      first event is a create marked ``imported``: only the ``imported`` test excludes it;
    - ``colon``: written directly, a version 1 under a key with a colon, at that key's derivation,
      whose first event is a create not imported: only the colon test excludes it;
    - ``taken``: an import at the ID EDITOR's create under ``k-taken`` would have derived.

    Returns:
        Each name's session ID.
    """
    source = Service(repo=MemorySessions(), clock=TickingClock())
    lone = await source.create(OWNER, question(), "lone")
    single = await source.export_package(OWNER, lone.id)
    driver = await built_museum(source)
    several = await source.export_package(OWNER, driver.sid)
    engine = make_engine(url)
    repo = SqlSessions(make_session_factory(engine))
    target = Service(repo=repo, clock=TickingClock())
    try:
        made = await created_the_old_way(repo, OWNER, "k-made", old_derivation(OWNER, "k-made"))
        v2 = await created_the_old_way(
            repo, OWNER, "k-made-v2", old_derivation(OWNER, "k-made-v2"), "v2"
        )
        hexed = await created_the_old_way(
            repo, OWNER, "k-made-hex", old_derivation(OWNER, "k-made-hex"), "hex"
        )
        odd = await created_the_old_way(repo, OWNER, "k-odd", "a-session-from-elsewhere")
        one = await target.import_package(READER, single, "one")
        many = await target.import_package(READER, several, "many")
        aimed = {**single, "id": old_derivation(EDITOR, "k-taken")}
        taken = await target.import_package(READER, aimed, "taken")
        imported = await written(repo, scoped(OWNER, "k-imported"), imported=True)
        colon = await written(repo, scoped(OWNER, "k-colon") + ":1", imported=False)
    finally:
        await engine.dispose()
    return {
        "made": made,
        "made-v2": v2,
        "made-hex": hexed,
        "odd": odd,
        "one": one.id,
        "many": many.id,
        "taken": taken.id,
        "imported": imported,
        "colon": colon,
    }


async def written(repo: SqlSessions, retry: str, *, imported: bool) -> str:
    """A version 1 under ``retry`` at that key's derivation, its first event a create."""
    sid = str(uuid5(NAMESPACE_URL, "review-session:" + retry))
    content = question()
    first = Event(
        actor=OWNER, at=TickingClock().now(), action="create", version=1, imported=imported
    )
    session = Session(
        id=sid, title=content.title, content=content, members={OWNER.id: "owner"}, history=[first]
    )
    await repo.append(service_module.sized(session), retry, "d", create=True)
    return sid


def rows(url: str, query: TextClause) -> list[tuple[object, ...]]:
    """``query``'s rows, through a connection closed before this returns."""
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(query)]
    finally:
        engine.dispose()


def stored(url: str) -> list[list[tuple[object, ...]]]:
    """Every session row the receipts must leave as it is."""
    return [rows(url, query) for query in STORED]


def receipts(url: str) -> list[tuple[object, ...]]:
    return rows(url, RECEIPTS)


def schema(url: str) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    return rows(url, VERSION), rows(url, TABLES)


@pytest.fixture
def before(worker_id: str) -> Iterator[str]:
    """An empty database at the revision before the change."""
    with scratch_database(f"creates_{worker_id}") as url:
        command.upgrade(alembic_config(url), BEFORE)
        yield url


@pytest.fixture
async def seeded(before: str) -> tuple[str, dict[str, str]]:
    return before, await seed(before)


@pytest.fixture
async def upgraded(seeded: tuple[str, dict[str, str]]) -> tuple[str, dict[str, str]]:
    url, ids = seeded
    command.upgrade(alembic_config(url), "heads")
    return url, ids


async def test_the_upgrade_records_each_create_the_service_made_and_nothing_else(
    seeded: tuple[str, dict[str, str]],
) -> None:
    """A receipt for each ``made``, whatever form it stored; ``odd``, the imports and every
    session row stay as they were."""
    url, ids = seeded
    rows = stored(url)
    command.upgrade(alembic_config(url), "heads")
    command.check(alembic_config(url))
    made = {name: f"k-{name}" for name in MADE}
    assert sorted((retry, sid) for retry, sid, _ in receipts(url)) == sorted(
        (scoped(OWNER, key), ids[name]) for name, key in made.items()
    )
    assert stored(url) == rows
    for name, key in made.items():
        assert ids[name] == old_derivation(OWNER, key)


async def test_the_upgrade_says_how_many_rows_it_skipped_and_names_none(
    seeded: tuple[str, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """A skip is never silent: with no logging set up, as on the migration command, the counts
    reach stderr; the line carries counts only, no session ID or key."""
    url, ids = seeded
    capsys.readouterr()
    command.upgrade(alembic_config(url), "heads")
    said = [line for line in capsys.readouterr().err.splitlines() if "create receipt" in line]
    assert said == [
        "Recorded 3 create receipts; skipped 1 session whose ID is not its retry key's derivation"
    ]
    keys = [scoped(OWNER, f"k-{name}") for name in [*MADE, "odd"]]
    for value in [*ids.values(), *keys]:
        assert value not in said[0]


async def test_after_the_upgrade_a_session_created_before_reads_as_it_did(
    seeded: tuple[str, dict[str, str]],
) -> None:
    url, ids = seeded
    engine = make_engine(url)
    repo = SqlSessions(make_session_factory(engine))
    try:
        read = {sid: await repo.read(sid) for sid in ids.values()}
        assert None not in read.values()
        command.upgrade(alembic_config(url), "heads")
        assert {sid: await repo.read(sid) for sid in ids.values()} == read
    finally:
        await engine.dispose()


@pytest.mark.parametrize("name", MADE)
async def test_after_the_upgrade_a_retry_of_an_old_create_returns_its_session(
    upgraded: tuple[str, dict[str, str]], name: str
) -> None:
    """In each stored receipt form. Same actor, key and input: the session it made; other input
    under the key: refused."""
    url, ids = upgraded
    engine = make_engine(url)
    service = Service(repo=SqlSessions(make_session_factory(engine)), clock=TickingClock())
    try:
        again = await service.create(OWNER, question(), f"k-{name}")
        assert again.id == ids[name]
        assert again.version == 1
        changed = question().model_copy(update={"title": "Another review"})
        with pytest.raises(RetryKeyReusedError, match="different input"):
            await service.create(OWNER, changed, f"k-{name}")
        fresh = await service.create(OWNER, question(), "k-fresh")
        assert UUID(fresh.id).version == 4
        assert fresh.id != old_derivation(OWNER, "k-fresh")
    finally:
        await engine.dispose()


async def test_as_before_a_retry_never_finds_a_session_whose_id_is_not_its_keys_derivation(
    upgraded: tuple[str, dict[str, str]],
) -> None:
    """Unchanged behaviour: a create under that key makes a new session, the old one untouched."""
    url, ids = upgraded
    rows = stored(url)
    engine = make_engine(url)
    repo = SqlSessions(make_session_factory(engine))
    service = Service(repo=repo, clock=TickingClock())
    try:
        made = await service.create(OWNER, question(), "k-odd")
        assert made.id not in ids.values()
        odd = [[row for row in table if row[0] == ids["odd"]] for table in rows]
        assert [[row for row in table if row[0] == ids["odd"]] for table in stored(url)] == odd
    finally:
        await engine.dispose()


async def test_after_the_upgrade_an_import_at_an_old_derived_id_no_longer_blocks_a_create(
    upgraded: tuple[str, dict[str, str]],
) -> None:
    url, ids = upgraded
    engine = make_engine(url)
    service = Service(repo=SqlSessions(make_session_factory(engine)), clock=TickingClock())
    try:
        made = await service.create(EDITOR, question(), "k-taken")
        assert made.id != ids["taken"]
        assert made.members == {EDITOR.id: "owner"}
    finally:
        await engine.dispose()


async def test_the_downgrade_drops_only_the_receipts_and_an_upgrade_records_them_again(
    seeded: tuple[str, dict[str, str]],
) -> None:
    url, _ = seeded
    config = alembic_config(url)
    rows, shape = stored(url), schema(url)
    command.upgrade(config, "heads")
    first = receipts(url)
    command.downgrade(config, BEFORE)
    assert stored(url) == rows
    assert schema(url) == shape
    command.upgrade(config, "heads")
    assert receipts(url) == first


async def test_offline_sql_refuses_a_database_that_holds_sessions(
    worker_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline SQL cannot check each row's derivation: its SQL passes empty and stops on any."""
    command.upgrade(alembic_config("postgresql+psycopg://offline/app"), f"{BEFORE}:heads", sql=True)
    rendered = capsys.readouterr().out
    start = rendered.index("DO $$")
    guard = rendered[start : rendered.index("END $$", start) + len("END $$")]
    with scratch_database(f"creates_offline_{worker_id}") as url:
        command.upgrade(alembic_config(url), BEFORE)
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(text(guard))  # an empty database is recorded offline
            await held(url)
            with pytest.raises(DBAPIError, match="online only"), engine.begin() as connection:
                connection.execute(text(guard))
        finally:
            engine.dispose()


async def held(url: str) -> None:
    """One session, created as the revision before stored it."""
    engine = make_engine(url)
    try:
        repo = SqlSessions(make_session_factory(engine))
        await created_the_old_way(repo, OWNER, "k-held", old_derivation(OWNER, "k-held"))
    finally:
        await engine.dispose()
