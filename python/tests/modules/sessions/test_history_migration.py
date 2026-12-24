"""Moving history out of snapshots, on a database seeded as the revision before it stored sessions.

Upgrade must read every version back exactly as it was stored; downgrade must leave the stored
text, and the index, exactly as they were before the upgrade.
"""

import json
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import Connection, create_engine, text

from conftest import alembic_config, scratch_database
from review_sessions.modules.common.adapters.db import make_engine, make_session_factory
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.domain.models import Session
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
