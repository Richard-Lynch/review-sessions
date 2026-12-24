"""What a session stores grows with what its writes send, not with the square of its writes.

Each workload writes through the real service on Postgres, then checks that every version reads
back byte for byte, against the same commands on the in-memory reference, and that the rows'
text stays under a fixed multiple of the bytes written. No version falls back to a checkpoint
for want of an exact patch, and the documents stay within A2.3's bound: twice the encoded
patches, one full version and the checkpoints the shift budget forced.
The constants hold each workload's measured ratio with room to spare; the measurements at
100, 1,000 and 5,000 writes are reported on https://github.com/Richard-Lynch/review-sessions/issues/18.
"""

import json
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

import pytest
from pydantic import JsonValue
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
    adopt_twenty,
    adopting,
    bound,
    discuss,
    distant_swaps,
    front_of_a_long_list,
    item,
    least,
    long_bodies,
    many_items,
    mid_list,
    operation,
    pooled,
    reference,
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
    # The list workloads (F1, X1): MARGINAL below holds what each further write stores.
    "distant swaps": (many_items(), distant_swaps, 200, 8.0),
    "re-parenting adds": (adopting(), reparent, 150, 24.0),
    "batched adoption": (pooled(), adopt_twenty, 10, 32.0),  # the setup's 200 items dominate
    "the front of a long list": ([item()], front_of_a_long_list, 12, 1.0),
}


# For the list workloads, what each further write adds, per byte its command sent, over each half
# of the run (``Stored.per_write``): its event, any revision and its patch; checkpoints are left
# out, since one half may hold one and the other none, and A2.3 bounds them over the run. A plain
# ratio over the whole run misleads at small counts: the setup's large commands dominate both
# the bytes sent and the rows. The constants are the larger half measured on the fixed
# generator, with a fifth or more to spare; a half may not exceed the one before by more than a
# quarter, so the cost of a write does not grow with the run.
#   distant swaps: 2.39 then 2.41 (a discussion entry and event, or two moves and an event).
#   re-parenting adds: 15.2 then 15.1 (each write stores its new item whole and its event).
#   batched adoption: 7.6 then 6.5 (twenty removals at the pool's end, the new item, the
#   event), where charging each removal the list's length replaced the pool's list: 11.2 then
#   6.8, shrinking with the list (X1). Ten writes of twenty: a longer pool holds every version
#   of a long list in memory twice, the reference's and the accounting's.
MARGINAL: dict[str, float] = {
    "distant swaps": 3.0,
    "re-parenting adds": 18.0,
    "batched adoption": 9.0,
}


# The one workload whose writes shift a long list (inserts at its front), so that the shift
# budget forces a checkpoint (A2.2): measured, it has one, and every other workload none. Any
# other that has one fails, so the bound's shift term cannot hide a generator's own shifts.
SHIFTING = {"the front of a long list"}


@pytest.mark.parametrize("name", list(WORKLOADS))
async def test_storage_grows_with_what_is_written_and_reads_back_exactly(
    database: Database, name: str
) -> None:
    setup, step, writes, ratio = WORKLOADS[name]
    kept: list[str] = []
    result = await run(database.factory, writes, step, setup, kept)
    database.sids.append(result.sid)
    if name in MARGINAL:
        first = len(setup) + 2  # the version the first step made
        half = writes // 2
        blocks = [
            result.per_write(first, first + half - 1),
            result.per_write(first + half, first + 2 * half - 1),
        ]
        assert max(blocks) <= MARGINAL[name], blocks
        assert blocks[1] <= 1.25 * blocks[0], blocks
    first, half = len(setup) + 2, writes // 2  # Y5: every workload, checkpoints included
    amortised = [
        result.amortised(first, first + half - 1),
        result.amortised(first + half, first + 2 * half - 1),
    ]
    assert amortised[1] <= 1.25 * amortised[0], amortised
    assert name in SHIFTING or "shift" not in result.causes, result.causes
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


def listwise(old: JsonValue, new: JsonValue, path: str = "") -> int:
    """A generator that edits objects as ``least`` does but replaces the outermost changed list
    whole (for a discussion entry, ``/content/items``)."""
    if json.dumps(old) == json.dumps(new):
        return 0
    if isinstance(old, dict) and isinstance(new, dict) and list(old) == list(new):
        return sum(listwise(old[key], new[key], f"{path}/{key}") for key in new)
    return operation("replace", path, new)


@pytest.mark.parametrize(
    ("writes", "step", "setup"),
    [
        pytest.param(200, discuss, [item()], id="discussion"),
        pytest.param(80, mid_list, many_items(), id="mid-list reorders"),
    ],
)
async def test_the_bound_fails_a_generator_that_stores_more_than_the_change(
    writes: int, step: Step, setup: Sequence[Command]
) -> None:
    """A2.3 is measured from the documents alone, so it catches the generators it is for (Y2).

    Over 200 discussion writes and 80 reorders: storing every version whole, and replacing the
    outermost changed list on each write, both pass it more than twice over; what the changes
    need stays within it.
    """
    docs = await reference(writes, step, setup)
    limit = bound(docs)
    first = len(json.dumps(docs[0]))
    every_version_whole = sum(len(json.dumps(doc)) for doc in docs)
    whole_lists = first + sum(listwise(old, new) for old, new in pairwise(docs))
    changes = first + sum(least(old, new) for old, new in pairwise(docs))
    assert changes <= limit
    assert every_version_whole > 2 * limit, (every_version_whole, limit)
    assert whole_lists > 2 * limit, (whole_lists, limit)
