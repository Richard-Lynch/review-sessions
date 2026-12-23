"""The ``Repository`` on Postgres: append-only snapshots, receipts, races and recoveries."""

from collections.abc import Sequence
from datetime import timedelta

import anyio
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import QueuePool

from review_sessions.modules.common.adapters.db import (
    make_engine,
    make_session_factory,
    transaction,
)
from review_sessions.modules.sessions.adapters.db import (
    MemberRow,
    NoteRow,
    RecoveryRow,
    RetryClaim,
    SessionRow,
    Snapshot,
    SqlSessions,
)
from review_sessions.modules.sessions.application import service as service_module
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.errors import InvalidError
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    Command,
    ConflictError,
    Event,
    Form,
    Item,
    Recovery,
    Session,
    StaleVersionError,
)
from review_sessions.modules.sessions.ports.inbound import Target
from review_sessions.modules.sessions.ports.outbound import NoteAppend, Repository
from tests.conftest import NOW
from tests.modules.sessions.fakes import MemorySessions
from tests.modules.sessions.museum import EDITOR, OWNER, READER, TickingClock, question
from tests.modules.sessions.test_lifecycle import built_museum

pytestmark = [pytest.mark.anyio, pytest.mark.integration]


def snapshot(sid: str = "s-1", version: int = 1, title: str = "Draft") -> Session:
    content = question()
    content.title = title
    return Session(
        id=sid,
        version=version,
        title=title,
        members={OWNER.id: "owner", READER.id: "reader"},
        content=content,
        history=[
            Event(actor=OWNER, at=NOW, action="create", version=n) for n in range(1, version + 1)
        ],
    )


@pytest.fixture
def repo(db_sessions: async_sessionmaker[AsyncSession]) -> Repository:
    return SqlSessions(db_sessions)


async def test_versions_are_appended_and_read_back(repo: Repository) -> None:
    first = await repo.append(snapshot(), "r1", "d1", create=True)
    second = await repo.append(snapshot(version=2, title="Second"), "r2", "d2")
    assert await repo.read("s-1") == second
    assert await repo.at_version("s-1", 1) == first
    assert await repo.at_version("s-1", 3) is None
    assert await repo.read("s-unknown") is None
    assert await repo.receipt("s-1", "r2") == ("d2", second)
    assert await repo.receipt("s-1", "r9") is None


async def test_key_order_reads_back_exactly(repo: Repository) -> None:
    """jsonb would sort these keys (shortest first); the stored order is the written one."""
    order = ["zeta-long-name", "b", "alpha", "mid"]
    form = Form(id="intake", version="1", answers=dict.fromkeys(order))
    item = Item(id="task-1", custom=dict.fromkeys(order, 1), form=form)
    stored = snapshot()
    stored.content.items.append(item)
    await repo.append(stored, "r1", "d1", create=True)
    again = await repo.read("s-1")
    assert again
    [read] = again.content.items
    assert list(read.custom) == order
    assert read.form
    assert list(read.form.answers) == order


async def test_one_writer_wins_each_version(repo: Repository) -> None:
    await repo.append(snapshot(), "r1", "d1", create=True)
    with pytest.raises(StaleVersionError):
        await repo.append(snapshot(title="Other"), "r2", "d2")
    latest = await repo.read("s-1")
    assert latest
    assert latest.title == "Draft"


async def test_a_retry_returns_its_receipt_and_never_writes_twice(repo: Repository) -> None:
    first = await repo.append(snapshot(), "r1", "d1", create=True)
    assert await repo.append(snapshot(title="Ignored"), "r1", "d1", create=True) == first
    with pytest.raises(ConflictError, match="different input") as caught:
        await repo.append(snapshot(version=2), "r1", "d-other")
    assert not isinstance(caught.value, StaleVersionError)


async def test_a_session_id_is_created_once(repo: Repository) -> None:
    await repo.append(snapshot(version=1), "r1", "d1", create=True)
    with pytest.raises(StaleVersionError):
        await repo.append(snapshot(version=7), "r2", "d2", create=True)
    assert await repo.at_version("s-1", 7) is None


async def test_visible_lists_latest_versions_of_member_sessions(repo: Repository) -> None:
    await repo.append(snapshot("s-b"), "r1", "d", create=True)
    await repo.append(snapshot("s-a"), "r1", "d", create=True)
    await repo.append(snapshot("s-a", 2, "Newer"), "r2", "d")
    hidden = snapshot("s-c")
    hidden.members = {EDITOR.id: "owner"}
    await repo.append(hidden, "r1", "d", create=True)
    rows = await repo.visible(READER.id, 0, 10)
    assert [(r.id, r.version, r.title, r.state) for r in rows] == [
        ("s-a", 2, "Newer", "draft"),
        ("s-b", 1, "Draft", "draft"),
    ]
    assert [r.id for r in await repo.visible(READER.id, 1, 1)] == ["s-b"]
    assert await repo.visible("nobody", 0, 10) == []


async def test_recoveries_belong_to_their_author(repo: Repository) -> None:
    kept = Recovery(
        sid="s-1", actor=EDITOR, at=NOW, base_version=1, operation="change", payload={"a": 1}
    )
    await repo.preserve(kept)
    await repo.preserve(
        Recovery(sid="s-1", actor=OWNER, at=NOW, base_version=1, operation="x", payload={})
    )
    assert await repo.recoveries("s-1", EDITOR.id) == [kept]
    assert await repo.recoveries("s-2", EDITOR.id) == []


async def test_concurrent_publishes_commit_exactly_once(database_url: str) -> None:
    """Two connections race to publish the same version: one wins, the loser's change is kept."""
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    service = Service(repo=SqlSessions(factory), clock=TickingClock())
    session = await service.create(OWNER, question(), "race-create")
    sid = session.id
    await service.mutate(
        OWNER,
        Target(sid=sid, version=1, retry_key="m"),
        Command(action="member", data={"id": EDITOR.id, "role": "editor"}),
    )
    outcomes: list[str] = []

    async def publish(actor_key: str) -> None:
        actor = OWNER if actor_key == "owner" else EDITOR
        try:
            await service.mutate(
                actor, Target(sid=sid, version=2, retry_key=actor_key), Command(action="publish")
            )
            outcomes.append("won")
        except StaleVersionError:
            outcomes.append("lost")

    try:
        async with anyio.create_task_group() as group:
            group.start_soon(publish, "owner")
            group.start_soon(publish, "editor")
        assert sorted(outcomes) == ["lost", "won"]
        latest = await service.get(OWNER, sid)
        assert (latest.version, len(latest.revisions)) == (3, 1)
        kept = [*await service.recoveries(OWNER, sid), *await service.recoveries(EDITOR, sid)]
        assert [(r.base_version, r.payload["action"]) for r in kept] == [(2, "publish")]
    finally:
        async with transaction(factory) as db:
            for table in (Snapshot, SessionRow, RecoveryRow, MemberRow, RetryClaim):
                await db.execute(delete(table).where(table.sid == sid))
        await engine.dispose()


async def test_concurrent_recoveries_keep_the_cap(database_url: str) -> None:
    """Concurrent stale writes by one author never leave more than the cap of recoveries."""
    engine = make_engine(database_url)
    repo = SqlSessions(make_session_factory(engine))

    def kept(n: int) -> Recovery:
        return Recovery(
            sid="s-cap",
            actor=EDITOR,
            at=NOW + timedelta(seconds=n),
            base_version=1,
            operation="change",
            payload={"n": n},
            retry=f"k{n}",
        )

    try:
        for n in range(MAX_RECOVERIES):
            await repo.preserve(kept(n))
        async with anyio.create_task_group() as group:
            for n in range(MAX_RECOVERIES, MAX_RECOVERIES + 20):
                group.start_soon(repo.preserve, kept(n))
        assert len(await repo.recoveries("s-cap", EDITOR.id)) == MAX_RECOVERIES
    finally:
        async with transaction(make_session_factory(engine)) as db:
            await db.execute(delete(RecoveryRow).where(RecoveryRow.sid == "s-cap"))
        await engine.dispose()


async def test_a_refused_export_returns_its_connection(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An export stopped by its size bound closes its stream: no connection stays checked out."""
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    service = Service(repo=SqlSessions(factory), clock=TickingClock())
    session = await service.create(OWNER, question(), "refused-export")
    for n in range(3):
        await service.mutate(
            OWNER,
            Target(sid=session.id, version=n + 1, retry_key=f"t{n}"),
            Command(action="add_item", data={"title": f"Item {n}"}),
        )
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", 1)
    try:
        with pytest.raises(InvalidError, match="too large to export"):
            await service.export_package(OWNER, session.id)
        pool = engine.sync_engine.pool
        assert isinstance(pool, QueuePool)
        assert pool.checkedout() == 0
    finally:
        async with transaction(factory) as db:
            for table in (Snapshot, SessionRow, RecoveryRow, MemberRow, RetryClaim):
                await db.execute(delete(table).where(table.sid == session.id))
        await engine.dispose()


async def test_preservation_after_settlement_on_another_connection_keeps_nothing(
    database_url: str,
) -> None:
    """A stale request that pauses, then keeps its change after the key commits, keeps nothing."""
    committing, keeping = make_engine(database_url), make_engine(database_url)
    first = SqlSessions(make_session_factory(committing))
    second = SqlSessions(make_session_factory(keeping))
    try:
        await first.append(snapshot("s-settle"), "r1", "d1", create=True)
        assert await second.receipt("s-settle", "late") is None  # the stale request's lookup
        await first.append(snapshot("s-settle", 2), "late", "d2")  # the refreshed one commits
        await second.preserve(
            Recovery(
                sid="s-settle",
                actor=EDITOR,
                at=NOW,
                base_version=1,
                operation="change",
                payload={"n": 1},
                retry="late",
            )
        )
        assert await first.recoveries("s-settle", EDITOR.id) == []
    finally:
        async with transaction(make_session_factory(committing)) as db:
            for table in (Snapshot, SessionRow, RecoveryRow, MemberRow, RetryClaim):
                await db.execute(delete(table).where(table.sid == "s-settle"))
        await committing.dispose()
        await keeping.dispose()


class Racing(SqlSessions):
    """Commits a competing snapshot of the same version just before each append."""

    async def append(
        self,
        snapshot: Session,
        retry: str,
        digest: str,
        *,
        create: bool = False,
        earlier: Sequence[Session] = (),
        notes: NoteAppend | None = None,
    ) -> Session:
        if not create:
            rival = snapshot.model_copy(update={"title": "Rival"})
            await super().append(rival, f"rival-{retry}", "rival")
        return await super().append(
            snapshot, retry, digest, create=create, earlier=earlier, notes=notes
        )


async def test_losing_the_race_at_commit_keeps_the_change(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    service = Service(repo=Racing(db_sessions), clock=TickingClock())
    session = await service.create(OWNER, question(), "c")
    target = Target(sid=session.id, version=1, retry_key="publish")
    with pytest.raises(StaleVersionError):
        await service.mutate(OWNER, target, Command(action="publish"))
    latest = await service.get(OWNER, session.id)
    assert (latest.version, latest.title) == (2, "Rival")
    kept = await service.recoveries(OWNER, session.id)
    assert [(r.base_version, r.operation) for r in kept] == [(1, "change")]


async def test_listing_reads_the_membership_index_kept_with_each_version(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    service = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    session = await service.create(OWNER, question(), "listed")
    grant = Command(action="member", data={"id": EDITOR.id, "role": "editor"})
    await service.mutate(OWNER, Target(sid=session.id, version=1, retry_key="g"), grant)
    assert [s.id for s in (await service.list_sessions(EDITOR)).sessions] == [session.id]
    revoke = Command(action="member", data={"id": EDITOR.id, "role": None})
    await service.mutate(OWNER, Target(sid=session.id, version=2, retry_key="r"), revoke)
    assert (await service.list_sessions(EDITOR)).sessions == []
    async with transaction(db_sessions) as db:
        rows = await db.scalars(select(MemberRow.actor_id).where(MemberRow.sid == session.id))
        assert list(rows) == [OWNER.id]
        await db.execute(delete(MemberRow).where(MemberRow.sid == session.id))
    assert (await service.list_sessions(OWNER)).sessions == []


async def test_a_created_sessions_package_restores_unchanged_into_a_clean_database(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """A move or a restore: the package carries the created (version-5 UUID) ID, kept as is."""
    source = Service(repo=MemorySessions(), clock=TickingClock())
    driver = await built_museum(source)
    package = await source.export_package(OWNER, driver.sid)
    assert package["id"] == driver.sid
    target = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    restored = await target.import_package(READER, package, "restore")
    assert restored.id == driver.sid
    assert restored.content == service_module.mark((await source.get(OWNER, driver.sid)).content)


async def test_a_created_sessions_package_reimports_once_the_original_is_gone(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    service = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    async with transaction(db_sessions) as db:  # lost: the original's rows are gone
        for table in (NoteRow, RecoveryRow, MemberRow, RetryClaim, Snapshot, SessionRow):
            await db.execute(delete(table).where(table.sid == driver.sid))
    restored = await service.import_package(OWNER, package, "restore")
    assert (restored.id, restored.members) == (driver.sid, {OWNER.id: "owner"})
