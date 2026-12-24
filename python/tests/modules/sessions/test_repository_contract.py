"""The storage contract, run against the memory fake and the Postgres adapter alike.

Tests on the fake are only as good as its likeness to production: every rule the service relies
on (version arbitration, retry receipts, private-note streams, recovery retention) is asserted
here once, for both.
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from datetime import timedelta
from uuid import uuid4

import anyio
import pytest
from pydantic import JsonValue
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.common.adapters.db import (
    make_engine,
    make_session_factory,
    transaction,
)
from review_sessions.modules.sessions.adapters import history
from review_sessions.modules.sessions.adapters.db import (
    EventRow,
    MemberRow,
    NoteRow,
    RetryClaim,
    RevisionRow,
    SessionRow,
    Snapshot,
    Split,
    SqlSessions,
    contents_at,
    lists_digests,
    session_at,
)
from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    Entry,
    Event,
    Item,
    NotesChangedError,
    Recovery,
    RetryKeyReusedError,
    Revision,
    Session,
    StaleVersionError,
)
from review_sessions.modules.sessions.ports.outbound import NoteAppend, Repository, Stage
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


async def test_only_a_create_records_which_session_its_retry_key_made(repo: Repository) -> None:
    """A create's key finds its session by itself; an import of a new session records nothing."""
    assert await repo.created("k-made") is None
    await repo.append(snapshot("imported"), "k-imported", "d1", create=True)
    assert await repo.created("k-imported") is None
    await repo.append_create(snapshot("made"), "k-made", "d2")
    assert await repo.created("k-made") == ("d2", snapshot("made"))
    assert await repo.append(snapshot("made", 2), "k-later", "d3") == snapshot("made", 2)
    assert await repo.created("k-made") == ("d2", snapshot("made"))  # still the first version


async def test_a_second_create_under_one_key_returns_the_first_or_is_refused(
    repo: Repository,
) -> None:
    """Under one key, a create with another ID returns the first's receipt, or is reused."""
    await repo.append_create(snapshot("first"), "k", "d")
    assert await repo.append_create(snapshot("second"), "k", "d") == snapshot("first")
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await repo.append_create(snapshot("third"), "k", "other")
    assert await repo.read("second") is None
    assert await repo.read("third") is None
    assert await repo.created("k") == ("d", snapshot("first"))


async def test_a_create_at_an_existing_id_is_stale_and_records_nothing(repo: Repository) -> None:
    """Even under the key and input that made the session: only a create's own key returns it."""
    await repo.append(snapshot("taken"), "k", "d", create=True)
    with pytest.raises(StaleVersionError):
        await repo.append_create(snapshot("taken"), "k", "d")
    assert await repo.created("k") is None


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


def add_item(after: Session) -> None:
    after.content.items.append(Item(id="task-1", custom={"x": 1, "y": 2, "z": [1, 2]}))


def reorder_custom(after: Session) -> None:
    custom = after.content.items[0].custom
    after.content.items[0].custom = {"z": custom["z"], "y": custom["y"], "x": custom["x"]}


def retype_a_number(after: Session) -> None:
    after.content.items[0].custom = {**after.content.items[0].custom, "x": 1.0}


def discuss(after: Session) -> None:
    entry = Entry(actor=OWNER, at=NOW, text=f"entry {after.version}")
    after.content.items[0].discussion.append(entry)


def publish(after: Session) -> None:
    content = after.content.model_copy(deep=True)
    number = len(after.revisions) + 1
    after.revisions.append(Revision(number=number, content=content, at=NOW, actor=OWNER))
    after.state = "published"


def import_an_unmatched_revision(after: Session) -> None:
    other = after.content.model_copy(deep=True)
    other.title = "Not the content of its publish version"
    number = len(after.revisions) + 1
    after.revisions.append(
        Revision(number=number, content=other, at=NOW, actor=OWNER, imported=True)
    )


def revise(after: Session) -> None:
    after.state = "draft"


def member(after: Session) -> None:
    after.members = {**after.members, EDITOR.id: "editor"}


def feedback(after: Session) -> None:
    after.feedback = {**after.feedback, "events": [{"seq": after.version, "k": [1, "x"]}]}


def title(after: Session) -> None:
    after.title = after.content.title = f"Title {after.version}"


CHANGES = {
    "add item": add_item,
    "reorder custom": reorder_custom,
    "retype a number": retype_a_number,
    "discuss": discuss,
    "publish": publish,
    "import an unmatched revision": import_an_unmatched_revision,
    "revise": revise,
    "member": member,
    "feedback": feedback,
    "title": title,
}


def following(previous: Session, change: str) -> Session:
    """The next version of ``previous`` after one kind of edit, with its history event."""
    after = previous.model_copy(deep=True)
    after.version += 1
    after.history.append(Event(actor=OWNER, at=NOW, action=change, version=after.version))
    CHANGES[change](after)
    return after


EDITS = [
    "add item",
    *["discuss"] * 6,
    "reorder custom",
    "publish",
    "feedback",
    "retype a number",
    "import an unmatched revision",
    "revise",
    "member",
    *["discuss", "title"] * 6,
    "publish",
    "feedback",
]


async def written(repo: Repository, sid: str) -> list[Session]:
    versions = [snapshot(sid)]
    await repo.append(versions[0], "k1", "d1", create=True)
    for change in EDITS:
        versions.append(following(versions[-1], change))
        await repo.append(versions[-1], f"k{versions[-1].version}", f"d{versions[-1].version}")
    return versions


async def test_every_version_reads_back_exactly_as_written(repo: Repository) -> None:
    """Text, not equality: key order and the written form of every number must survive."""
    versions = await written(repo, "s")
    for stored in versions:
        read = await repo.at_version("s", stored.version)
        assert read
        assert read.model_dump_json() == stored.model_dump_json()
        receipt = await repo.receipt("s", f"k{stored.version}")
        assert receipt
        assert receipt[1].model_dump_json() == stored.model_dump_json()
    latest = await repo.read("s")
    assert latest
    assert latest.model_dump_json() == versions[-1].model_dump_json()
    streamed = [s.model_dump_json() async for s in repo.versions("s")]
    assert streamed == [s.model_dump_json() for s in versions]
    assert list(latest.content.items[0].custom) == ["z", "y", "x"]


async def test_an_unmatched_revision_keeps_its_own_content(repo: Repository) -> None:
    versions = await written(repo, "s")
    latest = await repo.read("s")
    assert latest
    [first, unmatched, last] = latest.revisions
    assert unmatched.content.title == "Not the content of its publish version"
    assert unmatched.imported
    assert first.content == versions[9].content
    assert last.content.title == versions[-1].content.title


async def test_stages_stream_each_versions_state_and_content(repo: Repository) -> None:
    assert [stage async for stage in repo.stages("s")] == []
    versions = await written(repo, "s")
    await repo.append(snapshot("other"), "r", "d", create=True)
    stages = [stage async for stage in repo.stages("s")]
    assert stages == [Stage(version=s.version, state=s.state, content=s.content) for s in versions]
    assert [s.content.model_dump_json() for s in stages] == [
        s.content.model_dump_json() for s in versions
    ]


async def test_a_stream_reads_one_point_in_time_whatever_commits_meanwhile(
    repo: Repository,
) -> None:
    versions = await written(repo, "s")
    stream = repo.versions("s")
    streamed = [(await anext(stream)).model_dump_json()]
    for change in ["discuss", "publish"]:
        versions.append(following(versions[-1], change))
        await repo.append(versions[-1], f"k{versions[-1].version}", f"d{versions[-1].version}")
    streamed += [stored.model_dump_json() async for stored in stream]
    assert streamed == [stored.model_dump_json() for stored in versions[:-2]]


class CommitsMidRead(SqlSessions):
    """A write lands between the reads one stream makes: after the history, before the rows."""

    following: Session | None = None

    async def _replayed(
        self, db: AsyncSession, sid: str, last: int
    ) -> AsyncGenerator[tuple[Snapshot, dict[str, JsonValue]]]:
        if self.following is not None:
            appended, self.following = self.following, None
            await self.append(appended, "late", "late")
        async with aclosing(super()._replayed(db, sid, last)) as replayed:
            async for pair in replayed:
                yield pair


@pytest.mark.integration
@pytest.mark.parametrize("change", ["discuss", "publish"])
async def test_a_write_between_a_streams_reads_never_shortens_a_version(
    db_sessions: async_sessionmaker[AsyncSession], change: str
) -> None:
    """An append (one more event) and a publish (one more revision) are both left out whole."""
    repo = CommitsMidRead(db_sessions)
    versions = await written(repo, "s")
    repo.following = following(versions[-1], change)
    streamed = [stored.model_dump_json() async for stored in repo.versions("s")]
    assert streamed == [stored.model_dump_json() for stored in versions]


@pytest.mark.parametrize(
    "changed", ["an earlier event", "an earlier revision", "only the key order of a revision"]
)
async def test_a_version_never_changes_the_history_or_revisions_before_it(
    repo: Repository, changed: str
) -> None:
    versions = await written(repo, "s")
    after = following(versions[-1], "discuss")
    if changed == "an earlier event":
        after.history[1].action = "rewritten"
    elif changed == "an earlier revision":
        after.revisions[0].imported = not after.revisions[0].imported
    else:
        held = after.revisions[0].content.items[0]
        held.custom = dict(reversed(held.custom.items()))
    with pytest.raises(ValueError, match="never changes them"):
        await repo.append(after, "late", "late")
    latest = await repo.read("s")
    assert latest
    assert latest.model_dump_json() == versions[-1].model_dump_json()


type Reencode = Callable[[JsonValue], JsonValue]


def with_a_dropped_field(event: JsonValue) -> JsonValue:
    """The event as a model that has since dropped a field would have written it."""
    assert isinstance(event, dict)
    return {**event, "legacy": None}


def without_a_new_field(event: JsonValue) -> JsonValue:
    """The event as a model from before its last field existed would have written it."""
    assert isinstance(event, dict)
    return dict(list(event.items())[:-1])


async def written_by_an_older_model(
    factory: async_sessionmaker[AsyncSession], sid: str, reencode: Reencode
) -> None:
    """The latest row's digest as an earlier model's encoding of the same events made it."""
    async with transaction(factory) as db:
        row = await db.scalar(
            select(Snapshot).where(Snapshot.sid == sid).order_by(Snapshot.version.desc()).limit(1)
        )
        assert row
        rebuilt = await session_at(db, sid, row.version)
        assert rebuilt
        split = Split.of(rebuilt)
        history = [reencode(event) for event in split.history]
        kept = (len(history), len(split.revisions))
        _, digest = lists_digests(history, split.revisions, kept)
        assert digest != row.lists_digest  # the encodings really differ
        row.lists_digest = digest


OLDER_MODELS = [
    pytest.param(with_a_dropped_field, id="a field since dropped"),
    pytest.param(without_a_new_field, id="a field since added"),
]


@pytest.mark.integration
@pytest.mark.parametrize("reencode", OLDER_MODELS)
async def test_a_write_continues_a_session_an_older_model_encoded(
    db_sessions: async_sessionmaker[AsyncSession], reencode: Reencode
) -> None:
    """A change in how stored events encode never stops a session taking writes (X2)."""
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    await written_by_an_older_model(db_sessions, "s", reencode)
    after = following(versions[-1], "discuss")
    await repo.append(after, "late", "late")
    latest = await repo.read("s")
    assert latest
    assert latest.model_dump_json() == after.model_dump_json()
    await repo.append(following(after, "discuss"), "later", "later")  # and the one after


@pytest.mark.integration
@pytest.mark.parametrize("reencode", OLDER_MODELS)
async def test_a_changed_earlier_event_is_refused_whatever_model_encoded_it(
    db_sessions: async_sessionmaker[AsyncSession], reencode: Reencode
) -> None:
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    await written_by_an_older_model(db_sessions, "s", reencode)
    after = following(versions[-1], "discuss")
    after.history[1].action = "rewritten"
    with pytest.raises(ValueError, match="never changes them"):
        await repo.append(after, "late", "late")


@pytest.mark.integration
@pytest.mark.parametrize("lost", ["a middle version", "an event", "a revision"])
async def test_a_missing_row_is_an_error_never_a_shorter_stream(
    db_sessions: async_sessionmaker[AsyncSession], lost: str
) -> None:
    """A lost row stops the read with an error, never a stream that silently skips it (X5)."""
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    middle = len(versions) // 2
    async with transaction(db_sessions) as db:
        if lost == "a middle version":
            await db.execute(
                delete(Snapshot).where(Snapshot.sid == "s", Snapshot.version == middle)
            )
        elif lost == "an event":
            await db.execute(
                delete(EventRow).where(EventRow.sid == "s", EventRow.position == middle)
            )
        else:
            await db.execute(
                delete(RevisionRow).where(RevisionRow.sid == "s", RevisionRow.number == 1)
            )
    with pytest.raises(RuntimeError, match=r"missing|shorter"):
        _ = [stored async for stored in repo.versions("s")]
    if lost != "a middle version":  # a version read alone, too (Y6)
        with pytest.raises(RuntimeError, match="missing"):
            await repo.at_version("s", versions[-1].version)
    if lost == "a middle version":
        with pytest.raises(RuntimeError, match="missing"):
            _ = [stage async for stage in repo.stages("s")]


async def chained_row(factory: async_sessionmaker[AsyncSession], sid: str) -> tuple[int, int]:
    """A version stored as a patch at least two after its checkpoint, and the row before it."""
    async with factory() as db:
        rows = list(await db.scalars(select(Snapshot).where(Snapshot.sid == sid)))
    found = [(row.version, row.version - 1) for row in rows if row.version - row.base >= 2]
    assert found, "the written session has no chain of two patches"
    return max(found)


async def shared_chain_row(factory: async_sessionmaker[AsyncSession], sid: str) -> tuple[int, int]:
    """A shared revision's version stored as a patch two or more after its checkpoint, and the
    row inside that chain before it; that row is before the latest version's own chain, so only
    reading the revision's content can meet it."""
    async with factory() as db:
        rows = {
            row.version: row
            for row in await db.scalars(select(Snapshot).where(Snapshot.sid == sid))
        }
        shared = [
            row.version
            for row in await db.scalars(select(RevisionRow).where(RevisionRow.sid == sid))
            if row.data.get("content") is None
        ]
    latest = rows[max(rows)]
    found = [
        (v, v - 1) for v in shared if v in rows and v - rows[v].base >= 2 and v - 1 < latest.base
    ]
    assert found, "no shared revision two patches past a checkpoint, before the latest's chain"
    return found[0]


@pytest.mark.integration
@pytest.mark.parametrize("chain", ["its own chain", "a shared revision's chain"])
async def test_a_row_lost_inside_a_chain_is_refused_on_every_read(
    db_sessions: async_sessionmaker[AsyncSession], chain: str
) -> None:
    """A version rebuilt over a gap is an error, never a document missing a write (N2).

    The row before a version, inside the checkpoint chain that version replays, is deleted:
    either the version's own chain, or the chain of a version whose content a later shared
    revision reads. Reading it alone and streaming every version both refuse with a stated
    error, never a bare lookup failure and never a rebuild that skips the row.
    """
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    if chain == "its own chain":
        read, lost = await chained_row(db_sessions, "s")
    else:
        _, lost = await shared_chain_row(db_sessions, "s")
        read = versions[-1].version
    async with transaction(db_sessions) as db:
        await db.execute(delete(Snapshot).where(Snapshot.sid == "s", Snapshot.version == lost))
    with pytest.raises(RuntimeError, match="missing"):
        await repo.at_version("s", read)
    with pytest.raises(RuntimeError, match="missing"):
        _ = [stored async for stored in repo.versions("s")]


@pytest.mark.integration
async def test_a_row_stored_as_neither_document_nor_patch_stops_every_read(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """A patch row whose data is not a list is an error in the streams too, never the version
    before it passed off as this one (the single reads already refuse it)."""
    repo = SqlSessions(db_sessions)
    await written(repo, "s")
    version, _ = await chained_row(db_sessions, "s")
    neither: JsonValue = {"neither": True}
    async with transaction(db_sessions) as db:
        await db.execute(
            update(Snapshot)
            .where(Snapshot.sid == "s", Snapshot.version == version)
            .values(data=neither)
        )
    with pytest.raises(TypeError, match="neither a document nor a patch"):
        _ = [stored async for stored in repo.versions("s")]
    with pytest.raises(TypeError, match="neither a document nor a patch"):
        _ = [stage async for stage in repo.stages("s")]
    with pytest.raises(TypeError, match="neither a document nor a patch"):
        await repo.at_version("s", version)


@pytest.mark.integration
async def test_a_revision_whose_version_is_lost_is_an_error(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """A shared revision's content is read from its version: none stored is an error (Y6)."""
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    async with db_sessions() as db:
        with pytest.raises(RuntimeError, match="no stored version"):
            await contents_at(db, "s", [versions[-1].version + 1])


@pytest.mark.integration
async def test_a_patch_that_cannot_replay_stores_the_version_whole(
    db_sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A generator that emits a bad index never fails the write: a checkpoint is stored (X6)."""
    repo = SqlSessions(db_sessions)
    versions = await written(repo, "s")
    bad: JsonValue = [{"op": "remove", "path": "/content/items/999"}]
    monkeypatch.setattr(history, "difference", lambda _old, _new: bad)
    after = following(versions[-1], "discuss")
    await repo.append(after, "late", "late")
    latest = await repo.read("s")
    assert latest
    assert latest.model_dump_json() == after.model_dump_json()
    async with db_sessions() as db:
        row = await db.scalar(
            select(Snapshot).where(Snapshot.sid == "s", Snapshot.version == after.version)
        )
        assert row
        assert row.whole
