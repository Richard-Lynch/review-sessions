"""What a session stores grows with what its writes send, not with the square of its writes.

Each workload writes through the real service on Postgres, then checks that every version reads
back byte for byte, against the same commands on the in-memory reference, and that the rows'
text stays under a fixed multiple of the bytes written. No version falls back to a checkpoint
for want of an exact patch, and the documents stay within A2.3's bound: twice the encoded
patches, one full version and the checkpoints the shift budget forced.
The constants hold each workload's measured ratio with room to spare; the measurements at
100, 1,000 and 5,000 writes are reported on https://github.com/Richard-Lynch/review-sessions/issues/18.
"""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field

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
from review_sessions.modules.sessions.domain.models import Command
from tests.modules.sessions.workloads import (
    SMALL_CUSTOM,
    Step,
    adopting,
    discuss,
    distant_swaps,
    front_of_a_long_list,
    item,
    long_bodies,
    many_items,
    mid_list,
    remove_and_readd,
    reorder_custom,
    reparent,
    retitle,
    run,
    under_a_long_key,
)

pytestmark = [pytest.mark.anyio, pytest.mark.integration]


@dataclass
class Database:
    factory: async_sessionmaker[AsyncSession]
    sids: list[str] = field(default_factory=list)  # the sessions made, removed afterwards


@pytest.fixture
async def database(database_url: str) -> AsyncGenerator[Database]:
    """Committed writes on their own engine (the service commits), removed afterwards."""
    engine = make_engine(database_url)
    made = Database(make_session_factory(engine))
    try:
        yield made
    finally:
        async with transaction(made.factory) as db:
            for table in (Snapshot, SessionRow, MemberRow, RetryClaim):
                await db.execute(delete(table).where(table.sid.in_(made.sids)))
        await engine.dispose()


WORKLOADS: dict[str, tuple[Sequence[Command], Step, int, float]] = {
    # name: (setup, step, writes, the most the rows' text may be per byte written)
    # A discussion write sends one short text; it stores its event (actor, time, version) and
    # the entry (actor, time, text): about 13 times its bytes at 1,000 writes, flat beyond.
    "discussion": ([item()], discuss, 200, 16.0),
    "reorder a small custom object": ([item(custom=SMALL_CUSTOM)], reorder_custom, 200, 16.0),
    "remove and re-add a free-form key": (
        [item(custom=SMALL_CUSTOM)],
        remove_and_readd,
        200,
        16.0,
    ),
    "titles under long bodies": (long_bodies(), retitle, 60, 2.5),
    "mid-list reorders": (many_items(), mid_list, 80, 4.0),
    "a value under a long key": ([item()], under_a_long_key, 8, 2.5),
    # A swap of two distant items, the first growing by discussion, is two moves (F1): about
    # 4 times the bytes written at 100 writes and 3.5 at 1,000, where whole-item replacements
    # stored 12 and 113 times.
    "distant swaps, 100 writes": (many_items(), distant_swaps, 100, 8.0),
    "distant swaps, 200 writes": (many_items(), distant_swaps, 200, 8.0),
    # Adopting a child edits an earlier item and appends a new one: two small edits (F1). Each
    # write stores its new item whole, about 1.6 KB: 8 to 16 times the bytes written, where
    # rewriting the items between stored 146 times at 100 writes and 601 at 1,000.
    "re-parenting adds, 50 writes": (adopting(), reparent, 50, 24.0),
    "re-parenting adds, 150 writes": (adopting(), reparent, 150, 24.0),
    "the front of a long list": ([item()], front_of_a_long_list, 12, 1.0),
}


@pytest.mark.parametrize("name", list(WORKLOADS))
async def test_storage_grows_with_what_is_written_and_reads_back_exactly(
    database: Database, name: str
) -> None:
    setup, step, writes, ratio = WORKLOADS[name]
    kept: list[str] = []
    result = await run(database.factory, writes, step, setup, kept)
    database.sids.append(result.sid)
    assert result.text <= ratio * result.written, result
    assert "fallback" not in result.causes, result  # every version has an exact patch
    assert result.documents <= result.bound, result  # A2.3
    repo = SqlSessions(database.factory)
    for version, expected in enumerate(kept, 2):
        read = await repo.at_version(result.sid, version)
        assert read
        assert read.model_dump_json() == expected
    streamed = [session.model_dump_json() async for session in repo.versions(result.sid)]
    assert streamed[1:] == kept
