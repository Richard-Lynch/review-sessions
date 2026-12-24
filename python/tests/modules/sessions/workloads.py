"""Write workloads for the storage tests and measurements: what a session stores for what it sent.

Each workload drives the real service on Postgres, one command per write, and reports the bytes
the writes sent (each command as JSON) against the bytes the session's rows hold.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from unittest import mock
from uuid import uuid4

from pydantic import JsonValue
from sqlalchemy import Text, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.sessions.adapters.db import (
    EventRow,
    RevisionRow,
    Snapshot,
    Split,
    SqlSessions,
)
from review_sessions.modules.sessions.adapters.history import step
from review_sessions.modules.sessions.application import service as service_module
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.models import Command, Session
from review_sessions.modules.sessions.ports.inbound import Target
from tests.modules.sessions.fakes import MemorySessions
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
    documents: int  # the snapshot rows' text alone: the documents, whole or as patches
    patches: int  # every version's patch from the one before, encoded, stored or not
    causes: dict[str, int]  # how many versions are stored whole, by why, as counted here
    shift_checkpoints: int  # the bytes of the checkpoints the shift budget forced (A2.2)
    # Measured on the reference's versions alone, never on the generator or the rows: per
    # version, what its changed members need (``least``); and the largest document.
    smallest: int
    widest: int
    # The bytes each command sent; each version's document row, and its event and revision rows;
    # and which versions are checkpoints.
    sent: tuple[int, ...]
    rows: tuple[int, ...]
    lists: tuple[int, ...]
    whole: tuple[bool, ...]

    @property
    def bound(self) -> int:
        """A2.3: what the documents may hold at most, from sizes the generator never chose."""
        return 2 * self.smallest + self.widest + self.shift_checkpoints

    def per_write(self, first: int, last: int) -> float:
        """What versions ``first`` to ``last`` add, per byte their commands sent.

        Each adds its event, any revision and its patch. A checkpoint's document is left out:
        checkpoints come every so many writes, so one block may hold one and the next none, and
        A2.3 bounds them over the whole run. Versions count from 1, the creation, and command
        ``n`` (from 0) makes version ``n + 2``.
        """
        held = sum(
            self.lists[version - 1] + (0 if self.whole[version - 1] else self.rows[version - 1])
            for version in range(first, last + 1)
        )
        return held / sum(self.sent[first - 2 : last - 1])

    def amortised(self, first: int, last: int) -> float:
        """``per_write`` with each checkpoint's document spread over the chain it closes (Y5).

        A checkpoint at version ``c`` after one at ``p`` adds ``1 / (c - p)`` of its document to
        each of versions ``p + 1`` to ``c``; versions after the last checkpoint, whose chain is
        still open, take the share of the last chain closed. So every block pays for its
        checkpoints at the rate it incurs them, wherever they happen to fall.
        """
        share = [0.0] * len(self.whole)
        previous, rate = 1, 0.0
        for version in range(2, len(self.whole) + 1):
            if self.whole[version - 1]:
                rate = self.rows[version - 1] / (version - previous)
                for earlier in range(previous + 1, version + 1):
                    share[earlier - 1] = rate
                previous = version
        for version in range(previous + 1, len(self.whole) + 1):
            share[version - 1] = rate
        held = sum(share[version - 1] for version in range(first, last + 1))
        return self.per_write(first, last) + held / sum(self.sent[first - 2 : last - 1])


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


@dataclass(frozen=True)
class Accounting:
    documents: int
    patches: int
    causes: dict[str, int]
    shift_checkpoints: int
    smallest: int
    widest: int
    rows: tuple[int, ...]
    lists: tuple[int, ...]
    whole: tuple[bool, ...]


def operation(op: str, path: str, value: JsonValue = None) -> int:
    """The bytes of one RFC 6902 operation in a stored patch, its separator included."""
    written: dict[str, JsonValue] = {"op": op, "path": path}
    if op != "remove":
        written["value"] = value
    return len(json.dumps(written)) + 2


def pointer(path: str, token: str | int) -> str:
    return f"{path}/{str(token).replace('~', '~0').replace('/', '~1')}"


def least(old: JsonValue, new: JsonValue, path: str = "") -> int:
    """What an exact patch from ``old`` to ``new`` needs at most, per member that changed (Y2).

    Measured on the documents alone, never on a generator: an object whose shared keys kept
    their order costs its changed members, each counted the same way (so the session's
    ``version`` costs its own replace, not the document's), plus its added and removed keys; a
    list costs only what lies past its common prefix and suffix, element by element where the
    middle kept its length and as adds and removes where it did not. Anything else, and any
    value whose edits would cost more than replacing it, costs its replacement.
    """
    if json.dumps(old) == json.dumps(new):
        return 0
    whole = operation("replace", path, new)
    edits = whole
    if isinstance(old, dict) and isinstance(new, dict):
        kept = [key for key in old if key in new]
        added = [key for key in new if key not in old]
        if [key for key in new if key in old] == kept and list(new) == [*kept, *added]:
            edits = sum(least(old[key], new[key], pointer(path, key)) for key in kept)
            edits += sum(operation("add", pointer(path, key), new[key]) for key in added)
            edits += sum(operation("remove", pointer(path, key)) for key in old if key not in new)
    elif isinstance(old, list) and isinstance(new, list):
        shortest = min(len(old), len(new))
        start = 0
        while start < shortest and json.dumps(old[start]) == json.dumps(new[start]):
            start += 1
        end = 0
        while end < shortest - start and json.dumps(old[-1 - end]) == json.dumps(new[-1 - end]):
            end += 1
        was, now = old[start : len(old) - end], new[start : len(new) - end]
        if len(was) == len(now):
            pairs = enumerate(zip(was, now, strict=True), start)
            edits = sum(least(a, b, pointer(path, n)) for n, (a, b) in pairs)
        else:
            edits = sum(operation("remove", pointer(path, start)) for _ in was)
            edits += sum(
                operation("add", pointer(path, start + n), value) for n, value in enumerate(now)
            )
    return min(edits, whole)


async def reference(
    writes: int, step: Step, setup: Sequence[Command] = ()
) -> list[dict[str, JsonValue]]:
    """Each version's stored document (history and revisions apart), from the reference alone."""
    memory = MemorySessions()
    service = Service(repo=memory, clock=TickingClock())
    session = await service.create(OWNER, question(), f"create-{uuid4()}")
    docs = [Split.of(await held(memory, session.id)).doc]
    for number, planned in enumerate([*setup, *(None for _ in range(writes))]):
        command = planned or step(number - len(setup), session)
        target = Target(sid=session.id, version=session.version, retry_key=f"w{number}")
        session = await service.mutate(OWNER, target, command)
        docs.append(Split.of(await held(memory, session.id)).doc)
    return docs


def bound(docs: Sequence[JsonValue], shift_checkpoints: int = 0) -> int:
    """A2.3 over a run's documents: twice what the changes need, one whole version, and the
    checkpoints the shift budget forced."""
    changes = sum(least(old, new) for old, new in pairwise(docs))
    return 2 * changes + max(len(json.dumps(doc)) for doc in docs) + shift_checkpoints


async def by_version(db: AsyncSession, sid: str, last: int) -> tuple[tuple[int, ...], ...]:
    """Each version's document row, then its event and revision rows, as text."""
    documents, lists = [0] * last, [0] * last
    for column, table, into in (
        (Snapshot.version, Snapshot, documents),
        (EventRow.position, EventRow, lists),
        (RevisionRow.version, RevisionRow, lists),
    ):
        size = func.octet_length(func.cast(table.data, type_=Text()))
        for version, held in await db.execute(select(column, size).where(table.sid == sid)):
            into[version - 1] += held
    return tuple(documents), tuple(lists)


def unescaped(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def located(doc: JsonValue, path: str) -> tuple[JsonValue, str]:
    """The container a JSON pointer's last token is in, and that token (RFC 6901)."""
    tokens = [unescaped(token) for token in path.split("/")[1:]]
    parent = doc
    for token in tokens[:-1]:
        parent = parent[int(token)] if isinstance(parent, list) else obj(parent)[token]
    return parent, tokens[-1]


def obj(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, dict)
    return value


def replayed(doc: JsonValue, patch: JsonValue) -> tuple[JsonValue, int]:
    """RFC 6902 add, remove, replace and move, written here apart from the adapter's applier.

    Returns the document and the list elements the operations shifted: a removal at ``i`` of
    a list of ``n`` shifts ``n - i - 1``, an insert shifts the ``n - i`` after it.
    """
    doc = json.loads(json.dumps(doc))
    shifted = 0
    assert isinstance(patch, list)
    for raw in patch:
        operation = obj(raw)
        kind, path = operation["op"], str(operation["path"])
        value: JsonValue = json.loads(json.dumps(operation.get("value")))
        if kind == "move":
            source, token = located(doc, str(operation["from"]))
            assert isinstance(source, list)
            value = source.pop(int(token))
            shifted += len(source) - int(token)
            kind = "add"
        if not path:
            doc = value
            continue
        parent, token = located(doc, path)
        if isinstance(parent, list):
            index = int(token)
            if kind == "remove":
                del parent[index]
                shifted += len(parent) - index
            elif kind == "add":
                shifted += len(parent) - index
                parent.insert(index, value)
            else:
                parent[index] = value
        elif kind == "remove":
            del obj(parent)[token]
        else:
            obj(parent)[token] = value
    return doc, shifted


async def accounted(db: AsyncSession, sid: str, versions: Sequence[Session]) -> Accounting:
    """Each row explained from sizes measured here, against the reference's versions.

    Every patch row must replay, by this module's own applier, to the reference's exact text;
    for every version the generator must have an exact patch (no fallback checkpoint); and
    each checkpoint must be forced by a budget computed here from those sizes (A2.1, A2.2), with
    each row's recorded chain sums equal to the ones counted here.
    """
    query = select(Snapshot).where(Snapshot.sid == sid).order_by(Snapshot.version)
    rows = list(await db.scalars(query))
    assert [row.version for row in rows] == [version.version for version in versions]
    documents = patches = shift_checkpoints = smallest = widest = 0
    causes: dict[str, int] = {}
    previous: JsonValue = None
    chain_bytes = chain_shift = 0
    for row, version in zip(rows, versions, strict=True):
        doc = Split.of(version).doc
        text = json.dumps(doc)
        size = len(text)
        widest = max(widest, size)
        documents += len(json.dumps(row.data))
        if previous is None:
            assert row.whole
            causes["first"] = 1
        else:
            generated, _ = step(previous, doc)
            assert generated is not None, f"version {row.version}: no exact patch (a fallback)"
            rebuilt, shifted = replayed(previous, json.loads(json.dumps(generated)))
            assert json.dumps(rebuilt) == text, f"version {row.version}: the patch is not exact"
            added = len(json.dumps(generated))
            patches += added
            smallest += least(previous, doc)
            by_bytes = chain_bytes + added >= size
            by_shift = not by_bytes and chain_shift + shifted >= size
            assert row.whole == (by_bytes or by_shift), (row.version, by_bytes, by_shift)
            if by_bytes:
                causes["bytes"] = causes.get("bytes", 0) + 1
            elif by_shift:
                causes["shift"] = causes.get("shift", 0) + 1
                shift_checkpoints += size
            else:
                stored_patch, _ = replayed(previous, row.data)
                assert json.dumps(stored_patch) == text, f"version {row.version}: row not exact"
                chain_bytes, chain_shift = chain_bytes + added, chain_shift + shifted
        if row.whole:
            assert json.dumps(row.data) == text, f"version {row.version}: checkpoint not exact"
            chain_bytes = chain_shift = 0
        assert (row.chain_bytes, row.chain_shift) == (chain_bytes, chain_shift), row.version
        previous = doc
    rows_bytes, lists_bytes = await by_version(db, sid, len(versions))
    whole = tuple(row.whole for row in rows)
    return Accounting(
        documents,
        patches,
        causes,
        shift_checkpoints,
        smallest,
        widest,
        rows_bytes,
        lists_bytes,
        whole,
    )


async def held(memory: MemorySessions, sid: str) -> Session:
    stored = await memory.read(sid)
    assert stored
    return stored


def differing(got: str, want: str) -> str:
    """Where two texts first part, with a little of each around it."""
    at = next((n for n, (a, b) in enumerate(zip(got, want, strict=False)) if a != b), None)
    at = min(len(got), len(want)) if at is None else at
    return f"at {at}: got {got[at - 60 : at + 60]!r}, want {want[at - 60 : at + 60]!r}"


async def run(
    factory: async_sessionmaker[AsyncSession],
    writes: int,
    step: Step,
    setup: Sequence[Command] = (),
    kept: list[str] | None = None,
) -> Stored:
    """``setup`` then ``writes`` commands from ``step`` on a new session.

    ``kept``, if given, collects each version's expected JSON, for read-back checks. The
    expectation comes from the same commands run on the in-memory reference, never from a read
    of the repository under test, and each version's immediate read is checked against it.
    """
    repo = SqlSessions(factory)
    service = Service(repo=repo, clock=TickingClock())
    memory = MemorySessions()  # what the reference stores: the service returns more than that
    reference = Service(repo=memory, clock=TickingClock())
    key = f"create-{uuid4()}"
    # A create's ID is random: both stores get the same one, so the reference is that session.
    with mock.patch.object(service_module, "uuid4", return_value=uuid4()):
        session = await service.create(OWNER, question(), key)
        await reference.create(OWNER, question(), key)
    sid = session.id
    versions = [await held(memory, sid)]
    sent: list[int] = []
    before = len(session.model_dump_json().encode())
    commands = [*setup, *(None for _ in range(writes))]
    for number, planned in enumerate(commands):
        command = planned or step(number - len(setup), session)
        sent.append(len(command.model_dump_json().encode()))
        target = Target(sid=sid, version=session.version, retry_key=f"w{number}")
        session = await service.mutate(OWNER, target, command)
        await reference.mutate(OWNER, target, command)
        versions.append(await held(memory, sid))
        before += len(session.model_dump_json().encode())
        if kept is not None:
            latest = await repo.read(sid)
            assert latest
            got, want = latest.model_dump_json(), versions[-1].model_dump_json()
            assert got == want, differing(got, want)
            kept.append(versions[-1].model_dump_json())
    async with factory() as db:
        text, disk, checkpoints, largest = await stored(db, sid)
        accounting = await accounted(db, sid, versions)
    return Stored(
        sid,
        len(commands),
        sum(sent),
        text,
        disk,
        checkpoints,
        largest,
        before,
        accounting.documents,
        accounting.patches,
        accounting.causes,
        accounting.shift_checkpoints,
        accounting.smallest,
        accounting.widest,
        tuple(sent),
        accounting.rows,
        accounting.lists,
        accounting.whole,
    )


def item(**fields: JsonValue) -> Command:
    return Command(action="add_item", data={"id": "task-1", "title": "Task", **fields})


def discuss(number: int, _: Session, item_id: str = "task-1") -> Command:
    return Command(action="discuss", data={"id": item_id, "text": f"Entry {number:06d}."})


def distant_swaps(number: int, session: Session) -> Command:
    """Odd writes discuss the first item, so it grows; even ones swap it with the last."""
    if number % 2:
        return discuss(number, session, "i-0")
    order = [entry.id for entry in session.content.items]
    first = order.index("i-0")
    last = len(order) - 1 if first == 0 else 0
    order[first], order[last] = order[last], order[first]
    return Command(action="reorder_items", data={"order": order})


def adopting() -> list[Command]:
    """Forty items, then a parent of them all: each write below takes one from an earlier item."""
    children: list[JsonValue] = [f"i-{n}" for n in range(40)]
    parent = Command(action="add_item", data={"id": "root", "title": "Root", "children": children})
    return [*many_items(), parent]


POOL = 200  # leaves under one parent, adopted twenty at a time from the end of its list


def leaf(number: int) -> str:
    """A leaf's id, sixteen characters.

    Short enough that the leaves' list costs less to replace than twenty removals at its end
    were once charged (twenty times the list's length).
    """
    return f"leaf-{number:011d}"


def pooled() -> list[Command]:
    """Two hundred leaves, then a parent of them all: one long list of short ids."""
    leaves = [
        Command(action="add_item", data={"id": leaf(n), "title": f"Leaf {n}"}) for n in range(POOL)
    ]
    children: list[JsonValue] = [leaf(n) for n in range(POOL)]
    pool = Command(action="add_item", data={"id": "pool", "title": "Pool", "children": children})
    return [*leaves, pool]


def adopt_twenty(number: int, _: Session) -> Command:
    """A new item adopting the pool's last twenty leaves: twenty removed together at its end."""
    first = POOL - 20 * (number + 1)
    children: list[JsonValue] = [leaf(n) for n in range(first, first + 20)]
    data: dict[str, JsonValue] = {"id": f"box-{number}", "title": "Box", "children": children}
    return Command(action="add_item", data=data)


def reparent(number: int, _: Session) -> Command:
    """A new item at the end that adopts a child from an earlier item: an edit and an append."""
    data: dict[str, JsonValue] = {
        "id": f"new-{number}",
        "title": f"New {number}",
        "children": [f"i-{number % 40}"],
    }
    return Command(action="add_item", data=data)


def reorder_custom(number: int, session: Session) -> Command:
    """Odd writes discuss; even ones reverse the order of a small custom object's keys."""
    if number % 2:
        return discuss(number, session)
    custom = session.content.items[0].custom
    reordered = {key: custom[key] for key in reversed(list(custom))}
    return Command(action="patch_item", data={"id": "task-1", "custom": reordered})


def remove_and_readd(number: int, session: Session) -> Command:
    """Odd writes discuss; even ones take a free-form key away, or put it back at the end."""
    if number % 2:
        return discuss(number, session)
    custom = dict(session.content.items[0].custom)
    if "colour" in custom:
        del custom["colour"]
    else:
        custom["colour"] = "red"
    return Command(action="patch_item", data={"id": "task-1", "custom": custom})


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
