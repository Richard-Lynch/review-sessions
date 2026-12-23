"""The storage contract, run against the memory fake and the Postgres adapter alike.

Tests on the fake are only as good as its likeness to production: every rule the service relies
on (version arbitration, retry receipts, private-note streams, recovery retention) is asserted
here once, for both.
"""

from datetime import timedelta
from uuid import uuid4

import anyio
import pytest
from sqlalchemy import delete

from review_sessions.modules.common.adapters.db import (
    make_engine,
    make_session_factory,
    transaction,
)
from review_sessions.modules.sessions.adapters.db import (
    MemberRow,
    NoteRow,
    RetryClaim,
    SessionRow,
    Snapshot,
    SqlSessions,
)
from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    Event,
    NotesChangedError,
    Recovery,
    RetryKeyReusedError,
    Session,
    StaleVersionError,
)
from review_sessions.modules.sessions.ports.outbound import NoteAppend, Repository
from tests.conftest import NOW
from tests.modules.sessions.fakes import MemorySessions
from tests.modules.sessions.museum import EDITOR, OWNER, REVIEWER, question

pytestmark = pytest.mark.anyio


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.integration)])
def repo(request: pytest.FixtureRequest) -> Repository:
    if request.param == "memory":
        return MemorySessions()
    return SqlSessions(request.getfixturevalue("db_sessions"))


def snapshot(sid: str, version: int = 1) -> Session:
    content = question()
    history = [
        Event(actor=OWNER, at=NOW, action="create" if n == 1 else "change", version=n)
        for n in range(1, version + 1)
    ]
    return Session(
        id=sid,
        version=version,
        title=content.title,
        members={OWNER.id: "owner", REVIEWER.id: "reviewer"},
        content=content,
        history=history,
    )


def note(text: str) -> Response:
    return Response(
        seq=1, at=NOW, actor=REVIEWER, item_id="q-sunday", revision=1, comment=text, private=True
    )


async def test_one_snapshot_wins_each_version_and_a_retry_commits_once(repo: Repository) -> None:
    await repo.append(snapshot("s"), "r1", "d1", create=True)
    with pytest.raises(StaleVersionError):
        await repo.append(snapshot("s"), "r2", "d2", create=True)
    second = snapshot("s", 2)
    assert await repo.append(second, "r3", "d3") == second
    assert await repo.append(snapshot("s", 3), "r3", "d3") == second
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await repo.append(snapshot("s", 3), "r3", "other")
    with pytest.raises(StaleVersionError):
        await repo.append(snapshot("s", 2), "r4", "d4")
    assert await repo.receipt("s", "r3") == ("d3", second)
    assert await repo.at_version("s", 1) == snapshot("s")


async def test_notes_are_one_append_only_stream_per_author(repo: Repository) -> None:
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.append_notes("s", REVIEWER.id, 0, [note("a"), note("b")], "n1", "x")
    stored = await repo.notes("s", REVIEWER.id)
    assert [(e.seq, e.comment) for e in stored] == [(1, "a"), (2, "b")]
    assert await repo.notes("s", EDITOR.id) == []
    assert await repo.note_receipt("s", REVIEWER.id, "n1") == "x"
    assert await repo.note_receipt("s", EDITOR.id, "n1") is None
    await repo.append_notes("s", REVIEWER.id, 0, [note("a"), note("b")], "n1", "x")
    assert len(await repo.notes("s", REVIEWER.id)) == 2
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await repo.append_notes("s", REVIEWER.id, 2, [note("c")], "n1", "y")
    with pytest.raises(NotesChangedError):
        await repo.append_notes("s", REVIEWER.id, 1, [note("c")], "n2", "z")
    await repo.append_notes("s", EDITOR.id, 0, [note("e")], "e1", "x")
    assert [e.comment for e in await repo.notes("s", REVIEWER.id)] == ["a", "b"]
    assert await repo.read("s") == snapshot("s")


async def test_notes_beside_a_snapshot_commit_with_it_or_not_at_all(repo: Repository) -> None:
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.append_notes("s", REVIEWER.id, 0, [note("a")], "n1", "x")
    late = NoteAppend(REVIEWER.id, 0, [note("shared mark")])
    with pytest.raises(NotesChangedError):
        await repo.append(snapshot("s", 2), "r2", "d2", notes=late)
    assert await repo.at_version("s", 2) is None
    assert await repo.receipt("s", "r2") is None
    together = NoteAppend(REVIEWER.id, 1, [note("shared mark")])
    await repo.append(snapshot("s", 2), "r2", "d2", notes=together)
    assert [e.seq for e in await repo.notes("s", REVIEWER.id)] == [1, 2]
    assert await repo.note_receipt("s", REVIEWER.id, "r2") is None


def lost(n: int, retry: str, minutes: int) -> Recovery:
    return Recovery(
        sid="s",
        actor=EDITOR,
        at=NOW + timedelta(minutes=minutes),
        base_version=1,
        operation="change",
        payload={"n": n},
        retry=retry,
    )


async def test_recoveries_keep_the_latest_attempt_per_retry_and_the_newest_few(
    repo: Repository,
) -> None:
    await repo.preserve(lost(1, "same", 1))
    await repo.preserve(lost(2, "same", 2))
    kept = await repo.recoveries("s", EDITOR.id)
    assert [r.payload for r in kept] == [{"n": 2}]
    for n in range(MAX_RECOVERIES + 5):
        await repo.preserve(lost(n, f"k{n}", 10 + n))
    kept = await repo.recoveries("s", EDITOR.id)
    assert len(kept) == MAX_RECOVERIES
    assert [r.at for r in kept] == sorted(r.at for r in kept)
    assert kept[-1].payload == {"n": MAX_RECOVERIES + 4}
    assert {"n": 2} not in [r.payload for r in kept]
    assert await repo.recoveries("s", OWNER.id) == []


async def test_one_retry_key_commits_one_input_across_shared_and_private_writes(
    repo: Repository,
) -> None:
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.append_notes("s", REVIEWER.id, 0, [note("a")], "k", "note")
    with pytest.raises(RetryKeyReusedError):
        await repo.append(snapshot("s", 2), "k", "shared")
    await repo.append(snapshot("s", 2), "j", "shared")
    with pytest.raises(RetryKeyReusedError):
        await repo.append_notes("s", REVIEWER.id, 1, [note("b")], "j", "note")
    assert [e.comment for e in await repo.notes("s", REVIEWER.id)] == ["a"]
    assert (await repo.read("s")) == snapshot("s", 2)


async def race(repo: Repository, sid: str) -> list[str]:
    """A shared write and a private note under one retry key, started together."""
    await repo.append(snapshot(sid), "r", "d", create=True)
    outcomes: list[str] = []

    async def shared() -> None:
        try:
            await repo.append(snapshot(sid, 2), "k", "shared")
            outcomes.append("shared")
        except RetryKeyReusedError:
            outcomes.append("refused")

    async def private() -> None:
        try:
            await repo.append_notes(sid, REVIEWER.id, 0, [note("a")], "k", "note")
            outcomes.append("private")
        except RetryKeyReusedError:
            outcomes.append("refused")

    async with anyio.create_task_group() as group:
        group.start_soon(shared)
        group.start_soon(private)
    wrote_note = bool(await repo.notes(sid, REVIEWER.id))
    wrote_snapshot = await repo.at_version(sid, 2) is not None
    assert wrote_note != wrote_snapshot
    return sorted(outcomes)


async def test_a_racing_shared_and_private_write_under_one_key_commit_once() -> None:
    assert await race(MemorySessions(), "s") in (["refused", "shared"], ["private", "refused"])


@pytest.mark.integration
async def test_racing_writes_on_two_connections_commit_once(database_url: str) -> None:
    """Postgres arbitrates the claim itself: two connections, one claim."""
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    sid = f"race-{uuid4()}"
    try:
        assert await race(SqlSessions(factory), sid) in (
            ["refused", "shared"],
            ["private", "refused"],
        )
    finally:
        async with transaction(factory) as db:
            for table in (Snapshot, SessionRow, NoteRow, MemberRow, RetryClaim):
                await db.execute(delete(table).where(table.sid == sid))
        await engine.dispose()


async def test_committing_a_retry_key_settles_its_recovery(repo: Repository) -> None:
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.preserve(lost(1, "shared", 1))
    await repo.preserve(lost(2, "noted", 2))
    await repo.preserve(lost(3, "other", 3))
    await repo.append(snapshot("s", 2), "shared", "d2")
    await repo.append_notes("s", EDITOR.id, 0, [note("a")], "noted", "n")
    assert [r.payload for r in await repo.recoveries("s", EDITOR.id)] == [{"n": 3}]


async def test_an_author_dismisses_only_their_own_recovery(repo: Repository) -> None:
    kept = lost(1, "k", 1)
    await repo.preserve(kept)
    assert not await repo.dismiss("s", OWNER.id, kept.id)
    assert not await repo.dismiss("other", EDITOR.id, kept.id)
    assert await repo.dismiss("s", EDITOR.id, kept.id)
    assert not await repo.dismiss("s", EDITOR.id, kept.id)
    assert await repo.recoveries("s", EDITOR.id) == []


async def test_versions_reads_every_snapshot_in_order(repo: Repository) -> None:
    assert [stored async for stored in repo.versions("s")] == []
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.append(snapshot("s", 2), "r2", "d2")
    await repo.append(snapshot("other"), "r", "d", create=True)
    streamed = [stored async for stored in repo.versions("s")]
    assert streamed == [await repo.at_version("s", 1), await repo.at_version("s", 2)]


async def test_a_recovery_kept_after_its_key_committed_is_not_kept(repo: Repository) -> None:
    await repo.append(snapshot("s"), "r", "d", create=True)
    await repo.append(snapshot("s", 2), "late", "d2")
    await repo.preserve(lost(1, "late", 1))
    await repo.append_notes("s", EDITOR.id, 0, [note("a")], "noted", "n")
    await repo.preserve(lost(2, "noted", 2))
    assert await repo.recoveries("s", EDITOR.id) == []
