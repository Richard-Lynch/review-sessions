"""Write workloads for the storage tests and measurements: what a session stores for what it sent.

Each workload drives the real service on Postgres, one command per write, and reports the bytes
the writes sent (each command as JSON) against the bytes the session's rows hold.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import uuid4

from pydantic import JsonValue
from sqlalchemy import Text, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.sessions.adapters.db import (
    EventRow,
    RevisionRow,
    Snapshot,
    SqlSessions,
)
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.models import Command, Session
from review_sessions.modules.sessions.ports.inbound import Target
from tests.modules.sessions.museum import OWNER, TickingClock, question

type Step = Callable[[int, Session], Command]


@dataclass(frozen=True)
class Stored:
    """What one session's rows hold after a workload."""

    sid: str
    writes: int
    written: int  # the bytes the writes sent: each command as JSON
    text: int  # the rows' JSON text, as written
    disk: int  # the same values as Postgres stores them (compressed where large)
    checkpoints: int
    largest: int  # the largest version's document, as JSON
    before: int  # what one whole snapshot per version, the earlier schema, would hold


async def stored(db: AsyncSession, sid: str) -> tuple[int, int, int, int]:
    text = disk = 0
    for table in (Snapshot, EventRow, RevisionRow):
        query = select(
            func.coalesce(func.sum(func.octet_length(func.cast(table.data, type_=Text()))), 0),
            func.coalesce(func.sum(func.pg_column_size(table.data)), 0),
        ).where(table.sid == sid)
        row = (await db.execute(query)).one()
        text, disk = text + int(row[0]), disk + int(row[1])
    checkpoints = await db.scalar(
        select(func.count()).where(Snapshot.sid == sid, Snapshot.whole.is_(True))
    )
    largest = await db.scalar(
        select(func.max(func.octet_length(func.cast(Snapshot.data, type_=Text())))).where(
            Snapshot.sid == sid, Snapshot.whole.is_(True)
        )
    )
    return text, disk, checkpoints or 0, largest or 0


async def run(
    factory: async_sessionmaker[AsyncSession],
    writes: int,
    step: Step,
    setup: Sequence[Command] = (),
    kept: list[str] | None = None,
) -> Stored:
    """``setup`` then ``writes`` commands from ``step`` on a new session.

    ``kept``, if given, collects each stored version's JSON as written, for read-back checks.
    """
    repo = SqlSessions(factory)
    service = Service(repo=repo, clock=TickingClock())
    session = await service.create(OWNER, question(), f"create-{uuid4()}")  # a new session
    sid = session.id
    written = 0
    before = len(session.model_dump_json().encode())
    commands = [*setup, *(None for _ in range(writes))]
    for number, planned in enumerate(commands):
        command = planned or step(number - len(setup), session)
        written += len(command.model_dump_json().encode())
        target = Target(sid=sid, version=session.version, retry_key=f"w{number}")
        session = await service.mutate(OWNER, target, command)
        before += len(session.model_dump_json().encode())
        if kept is not None:
            latest = await repo.read(sid)
            assert latest
            kept.append(latest.model_dump_json())
    async with factory() as db:
        text, disk, checkpoints, largest = await stored(db, sid)
    return Stored(sid, len(commands), written, text, disk, checkpoints, largest, before)


def item(**fields: JsonValue) -> Command:
    return Command(action="add_item", data={"id": "task-1", "title": "Task", **fields})


def discuss(number: int, _: Session) -> Command:
    return Command(action="discuss", data={"id": "task-1", "text": f"Entry {number:06d}."})


def reorder_custom(number: int, session: Session) -> Command:
    """Odd writes discuss; even ones reverse the order of a small custom object's keys."""
    if number % 2:
        return discuss(number, session)
    custom = session.content.items[0].custom
    reordered = {key: custom[key] for key in reversed(list(custom))}
    return Command(action="patch_item", data={"id": "task-1", "custom": reordered})


SMALL_CUSTOM: dict[str, JsonValue] = {"colour": "red", "size": 3, "tags": ["a", "b"], "ok": True}
LONG_KEY = "k" * 1_000_000


def under_a_long_key(number: int, _: Session) -> Command:
    return Command(action="patch_item", data={"id": "task-1", "custom": {LONG_KEY: number}})


NUMBERS = list(range(100_000, 200_000))


def front_of_a_long_list(number: int, _: Session) -> Command:
    """Insert at the front of 100,000 six-digit integers, then take it away again."""
    xs = [999_999, *NUMBERS] if number % 2 == 0 else NUMBERS
    return Command(action="patch_item", data={"id": "task-1", "custom": {"xs": xs}})


def long_bodies() -> list[Command]:
    """Nine items of 190,000 characters each."""
    return [
        Command(
            action="add_item",
            data={"id": f"long-{n}", "title": f"Long {n}", "body": f"{n}" * 190_000},
        )
        for n in range(9)
    ]


def retitle(number: int, _: Session) -> Command:
    return Command(action="patch_item", data={"id": f"long-{number % 9}", "title": f"T{number}"})


def mid_list(number: int, session: Session) -> Command:
    """Reorder the middle of a list of items: move one item from the middle to the end."""
    order = [entry.id for entry in session.content.items]
    middle = order.pop(len(order) // 2)
    del number
    return Command(action="reorder_items", data={"order": [*order, middle]})


def many_items() -> list[Command]:
    return [
        Command(action="add_item", data={"id": f"i-{n}", "title": f"Item {n}", "body": "b" * 500})
        for n in range(40)
    ]
