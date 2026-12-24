"""Moving history out of snapshots, on a database seeded as the revision before it stored sessions.

Upgrade must read every version back exactly as it was stored; downgrade must leave the stored
text, and the index, exactly as they were before the upgrade.
"""

import json
from collections.abc import Callable, Iterator

import pytest
import sqlalchemy
from alembic import command
from sqlalchemy import Connection, Insert, TableClause, create_engine, text
from sqlalchemy.exc import DBAPIError

from conftest import alembic_config, scratch_database
from review_sessions.modules.common.adapters.db import make_engine, make_session_factory
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.domain.models import Session
from tests.conftest import NOW
from tests.modules.sessions.test_repository_contract import EDITS, following, snapshot

pytestmark = [pytest.mark.anyio, pytest.mark.integration]

BEFORE = "6d8066f6a0f7"  # the revision before history moved out
INSERT = text(
    "INSERT INTO sessions_snapshots (sid, version, retry_key, digest, data) "
    "VALUES (:sid, :version, :key, :digest, CAST(:data AS json))"
)
TEXTS = text("SELECT sid, version, data::text FROM sessions_snapshots ORDER BY sid, version")
INDEX = text("SELECT sid, created_at FROM sessions_index ORDER BY sid")


def sessions(sid: str) -> list[Session]:
    versions = [snapshot(sid)]
    for change in EDITS:
        versions.append(following(versions[-1], change))
    return versions


def jsonb_text(record: str) -> str:
    """How Postgres prints ``jsonb``: its own spacing, keys by length, text unescaped."""

    def ordered(value: object) -> object:
        if isinstance(value, dict):
            keys = sorted(value, key=lambda key: (len(key.encode()), key.encode()))
            return {key: ordered(value[key]) for key in keys}
        if isinstance(value, list):
            return [ordered(item) for item in value]
        return value

    return json.dumps(ordered(json.loads(record)), ensure_ascii=False)


def seed(connection: Connection) -> dict[str, list[str]]:
    """Two sessions as the earlier revision stored them; ``old`` predates the index."""
    stored: dict[str, list[str]] = {}
    for sid, listed in (("current", True), ("old", False)):
        versions = sessions(sid)
        if sid == "old":
            versions[2].content.items[0].title = "Gallery \u00e9t\u00e9 \u2014 na\u00efve"
            for later in versions[3:]:
                later.content.items[0].title = versions[2].content.items[0].title
        texts = [json.dumps(version.model_dump(mode="json")) for version in versions]
        if listed:
            add = text("INSERT INTO sessions_index (sid, created_at) VALUES (:sid, :at)")
            connection.execute(add, {"sid": sid, "at": versions[0].history[0].at})
        else:
            texts = [jsonb_text(record) for record in texts]
        stored[sid] = texts
        for number, record in enumerate(texts, 1):
            row = {"sid": sid, "version": number, "key": f"k{number}", "digest": "d"}
            connection.execute(INSERT, {**row, "data": record})
    return stored


@pytest.fixture
def seeded(worker_id: str) -> Iterator[tuple[str, dict[str, list[str]], list[tuple[object, ...]]]]:
    with scratch_database(f"history_{worker_id}") as url:
        command.upgrade(alembic_config(url), BEFORE)
        engine = create_engine(url)
        with engine.begin() as connection:
            stored = seed(connection)
            index = [tuple(row) for row in connection.execute(INDEX)]
        engine.dispose()
        yield url, stored, index


async def test_upgrade_reads_back_every_version_and_downgrade_restores_the_text(
    seeded: tuple[str, dict[str, list[str]], list[tuple[object, ...]]],
) -> None:
    url, stored, index = seeded
    config = alembic_config(url)
    command.upgrade(config, "heads")
    command.check(config)
    engine = make_engine(url)
    repo = SqlSessions(make_session_factory(engine))
    try:
        for sid, texts in stored.items():
            for number, record in enumerate(texts, 1):
                read = await repo.at_version(sid, number)
                assert read
                assert (
                    read.model_dump_json() == Session.model_validate_json(record).model_dump_json()
                )
            streamed = [version.model_dump_json() async for version in repo.versions(sid)]
            assert streamed == [Session.model_validate_json(t).model_dump_json() for t in texts]
    finally:
        await engine.dispose()
    command.downgrade(config, BEFORE)
    sync = create_engine(url)
    with sync.connect() as connection:
        after = {(row[0], row[1]): row[2] for row in connection.execute(TEXTS)}
        assert [tuple(row) for row in connection.execute(INDEX)] == index
    sync.dispose()
    expected = {
        (sid, number): record
        for sid, texts in stored.items()
        for number, record in enumerate(texts, 1)
    }
    assert after == expected


async def test_after_the_upgrade_a_write_continues_each_session_and_never_rewrites_it(
    seeded: tuple[str, dict[str, list[str]], list[tuple[object, ...]]],
) -> None:
    """The digests the upgrade wrote are the application's own, and a kept text has none.

    ``current`` was stored by ``json.dumps`` and carries digests; ``old`` was stored as jsonb
    prints, so its texts are kept and the first write after it compares the rebuilt rows.
    """
    url, stored, _ = seeded
    command.upgrade(alembic_config(url), "heads")
    engine = make_engine(url)
    repo = SqlSessions(make_session_factory(engine))
    try:
        for sid in stored:
            latest = await repo.read(sid)
            assert latest
            rewritten = following(latest, "discuss")
            rewritten.history[0].action = "rewritten"
            with pytest.raises(ValueError, match="never changes them"):
                await repo.append(rewritten, "rewrite", "rewrite")
            continued = following(latest, "discuss")
            await repo.append(continued, "next", "next")
            again = following(continued, "publish")
            await repo.append(again, "again", "again")
            read = await repo.read(sid)
            assert read
            assert read.model_dump_json() == again.model_dump_json()
    finally:
        await engine.dispose()


VERSION = text("SELECT version_num FROM alembic_version")


REVISION = "9b2b58cd468b"
TABLES = text(
    "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
    "WHERE table_schema = 'public' ORDER BY table_name, column_name"
)


def state(url: str) -> tuple[object, ...]:
    """What a refused upgrade must leave alone, read through a fresh connection."""
    engine = create_engine(url)
    with engine.connect() as connection:
        found = (
            connection.scalar(VERSION),
            [tuple(row) for row in connection.execute(TEXTS)],
            [tuple(row) for row in connection.execute(INDEX)],
            [tuple(row) for row in connection.execute(TABLES)],
        )
    engine.dispose()
    return found


def broken_texts(broken: str) -> tuple[list[str], bool]:
    """Three versions of one session, the third broken; and whether it has an index row."""
    versions = sessions("broken")[:3]
    texts = [json.dumps(version.model_dump(mode="json")) for version in versions]
    record = json.loads(texts[2])
    if broken == "rewritten history":
        record["history"][0]["action"] = "rewritten"
    elif broken == "no history key":
        del record["history"]
    elif broken == "not an object":
        record = [record]
    else:  # older than the index, and no history to date it by
        texts = [json.dumps({**json.loads(t), "history": []}) for t in texts]
        return texts, False
    texts[2] = json.dumps(record)
    return texts, True


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("rewritten history", "does not extend"),
        ("no history key", "not a whole session"),
        ("not an object", "not a whole session"),
        ("older than the index, with no history", "has no history"),
    ],
)
def test_upgrade_stops_on_a_version_it_cannot_move_and_changes_nothing(
    worker_id: str, broken: str, reason: str
) -> None:
    """Any version that would not read back exactly stops the upgrade, in its one transaction."""
    texts, indexed = broken_texts(broken)
    with scratch_database(f"history_stop_{worker_id}") as url:
        config = alembic_config(url)
        command.upgrade(config, BEFORE)
        engine = create_engine(url)
        with engine.begin() as connection:
            if indexed:
                add = text("INSERT INTO sessions_index (sid, created_at) VALUES (:sid, :at)")
                connection.execute(add, {"sid": "broken", "at": NOW})
            for number, data in enumerate(texts, 1):
                row = {"sid": "broken", "version": number, "key": f"k{number}", "digest": "d"}
                connection.execute(INSERT, {**row, "data": data})
        engine.dispose()
        before = state(url)
        with pytest.raises(RuntimeError, match=reason):
            command.upgrade(config, "heads")
        assert state(url) == before
        assert before[0] == BEFORE


@pytest.mark.parametrize(
    "direction",
    [f"{BEFORE}:{REVISION}", f"{REVISION}:{BEFORE}"],
    ids=["upgrade", "downgrade"],
)
def test_offline_sql_refuses_a_database_that_holds_sessions(
    worker_id: str, capsys: pytest.CaptureFixture[str], direction: str
) -> None:
    """Offline SQL cannot rebuild and compare versions: either way, its SQL stops on any."""
    offline = alembic_config("postgresql+psycopg://offline/app")
    if direction.startswith(BEFORE):
        command.upgrade(offline, direction, sql=True)
    else:
        command.downgrade(offline, direction, sql=True)
    rendered = capsys.readouterr().out
    start = rendered.index("DO $$")
    guard = rendered[start : rendered.index("END $$", start) + len("END $$")]
    with scratch_database(f"history_offline_{worker_id}") as url:
        command.upgrade(alembic_config(url), BEFORE)
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(text(guard))  # an empty database converts offline
        with engine.begin() as connection:
            data = json.dumps(snapshot("held").model_dump(mode="json"))
            row = {"sid": "held", "version": 1, "key": "k1", "digest": "d", "data": data}
            connection.execute(INSERT, row)
        with pytest.raises(DBAPIError, match="converted online only"), engine.begin() as connection:
            connection.execute(text(guard))
        engine.dispose()


class Corrupting:
    """An insert into one table whose rows are changed on the way in."""

    def __init__(self, statement: Insert, change: Callable[[dict[str, object]], dict[str, object]]):
        self.statement, self.change = statement, change

    def values(self, row: dict[str, object]) -> Insert:
        return self.statement.values(self.change(row))


def nulled(row: dict[str, object]) -> dict[str, object]:
    data = row["data"]
    assert isinstance(data, dict)
    return {**row, "data": {**data, "content": None}}


def shifted(row: dict[str, object]) -> dict[str, object]:
    position = row["position"]
    assert isinstance(position, int)
    return {**row, "position": position + 1}


@pytest.mark.parametrize(
    ("table", "change", "reason"),
    [
        ("sessions_revisions", nulled, "does not rebuild"),
        ("sessions_events", shifted, "not written in order"),
    ],
    ids=["a revision's content dropped", "events out of place"],
)
def test_the_upgrade_checks_the_rows_it_wrote_not_the_record_it_read(
    seeded: tuple[str, dict[str, list[str]], list[tuple[object, ...]]],
    monkeypatch: pytest.MonkeyPatch,
    table: str,
    change: Callable[[dict[str, object]], dict[str, object]],
    reason: str,
) -> None:
    url, _, _ = seeded
    before = state(url)
    real = sqlalchemy.insert

    def insert(target: TableClause) -> Insert | Corrupting:
        statement = real(target)
        return Corrupting(statement, change) if target.name == table else statement

    monkeypatch.setattr(sqlalchemy, "insert", insert)
    with pytest.raises(RuntimeError, match=reason):
        command.upgrade(alembic_config(url), "heads")
    monkeypatch.undo()
    assert state(url) == before  # earlier sessions had converted: all of it rolled back
