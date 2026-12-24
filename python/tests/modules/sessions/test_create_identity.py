"""A created session's ID is random, not derived from its creator and retry key.

https://github.com/Richard-Lynch/review-sessions/issues/19: anyone who knows an actor's ID and
retry key could compute the ID that actor's next create would take, and import a package there
first. These tests pin the change: a create takes an ID no one can compute in advance, and a
repeated create still returns the session it made, also after a restart.
"""

import asyncio
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.common.adapters.db import (
    make_engine,
    make_session_factory,
    transaction,
)
from review_sessions.modules.sessions.adapters.db import (
    MemberRow,
    RetryClaim,
    SessionRow,
    Snapshot,
    SqlSessions,
)
from review_sessions.modules.sessions.application.service import Service, scoped
from review_sessions.modules.sessions.domain.models import Actor, RetryKeyReusedError, Session
from review_sessions.modules.sessions.ports.outbound import Repository
from tests.modules.sessions.fakes import MemorySessions
from tests.modules.sessions.museum import EDITOR, OWNER, READER, TickingClock, question

pytestmark = pytest.mark.anyio


def old_derivation(actor: Actor, key: str) -> str:
    """The ID a create took before this change: a function of the actor and key alone."""
    return str(uuid5(NAMESPACE_URL, "review-session:" + scoped(actor, key)))


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.integration)])
def store(request: pytest.FixtureRequest) -> Repository:
    """One store, shared by every service a test builds over it (a restart keeps the data)."""
    if request.param == "memory":
        return MemorySessions()
    sessions: async_sessionmaker[AsyncSession] = request.getfixturevalue("db_sessions")
    return SqlSessions(sessions)


def started(store: Repository) -> Service:
    """A freshly started service over ``store``."""
    return Service(repo=store, clock=TickingClock())


async def test_a_create_does_not_take_the_id_its_actor_and_key_derive(store: Repository) -> None:
    made = await started(store).create(OWNER, question(), "first")
    assert made.id != old_derivation(OWNER, "first")
    assert UUID(made.id).version == 4  # the same form as before, from the random source


async def test_an_import_at_the_old_derived_id_does_not_block_a_create(store: Repository) -> None:
    """The attack in the issue: a package placed first at the ID the next create would take."""
    service = started(store)
    seed = await service.create(OWNER, question(), "seed")
    package = await service.export_package(OWNER, seed.id)
    aimed = old_derivation(EDITOR, "their-next-create")
    await service.import_package(READER, {**package, "id": aimed}, "aimed")
    made = await service.create(EDITOR, question(), "their-next-create")
    assert made.id != aimed
    assert made.members == {EDITOR.id: "owner"}


async def test_two_creates_under_different_keys_take_different_ids(store: Repository) -> None:
    service = started(store)
    first = await service.create(OWNER, question(), "one")
    second = await service.create(OWNER, question(), "two")
    assert first.id != second.id


async def test_a_repeated_create_returns_the_session_it_made(store: Repository) -> None:
    service = started(store)
    first = await service.create(OWNER, question(), "again")
    assert await service.create(OWNER, question(), "again") == first


async def test_a_repeated_create_after_a_restart_returns_the_session_it_made(
    store: Repository,
) -> None:
    """The ID is no longer recomputed, so the repeat must find the create through storage."""
    first = await started(store).create(OWNER, question(), "restart")
    assert await started(store).create(OWNER, question(), "restart") == first


async def test_a_repeated_create_with_other_input_is_a_reused_key(store: Repository) -> None:
    service = started(store)
    await service.create(OWNER, question(), "reused")
    changed = question().model_copy(update={"title": "Another review"})
    with pytest.raises(RetryKeyReusedError, match="Retry key was used with different input"):
        await service.create(OWNER, changed, "reused")


async def test_the_same_key_for_two_actors_makes_two_sessions(store: Repository) -> None:
    service = started(store)
    mine = await service.create(OWNER, question(), "shared-key")
    theirs = await service.create(EDITOR, question(), "shared-key")
    assert mine.id != theirs.id


@pytest.mark.integration
async def test_two_creates_racing_on_one_key_make_one_session(database_url: str) -> None:
    """Two services, each on its own connection, both creating under one key at once."""
    engines = [make_engine(database_url) for _ in range(2)]
    factories = [make_session_factory(engine) for engine in engines]
    key = f"race-{uuid4()}"
    made: list[str] = []
    try:
        results = await asyncio.gather(
            *(started(SqlSessions(f)).create(OWNER, question(), key) for f in factories),
            return_exceptions=True,
        )
        sessions = [r for r in results if isinstance(r, Session)]
        made = [r.id for r in sessions]
        for result in results:
            if isinstance(result, BaseException):
                raise result
        first, second = sessions
        assert first.id == second.id
        assert first == second
    finally:
        async with transaction(factories[0]) as db:
            for table in (Snapshot, MemberRow, RetryClaim, SessionRow):
                await db.execute(delete(table).where(table.sid.in_(made)))
        for engine in engines:
            await engine.dispose()
