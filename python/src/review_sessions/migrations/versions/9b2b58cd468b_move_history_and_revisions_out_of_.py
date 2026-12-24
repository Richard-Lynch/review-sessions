"""move history and revisions out of snapshots.

Revision ID: 9b2b58cd468b
Revises: 6d8066f6a0f7
Create Date: 2026-12-24 00:16:34.666563

Each snapshot held its session's whole history and every revision, so a session's storage grew
with the square of its writes. Upgrade moves them to ``sessions_events`` and
``sessions_revisions`` (a revision keeps no content when its content is byte-identical to its
version's) and stores each version's remaining document as a checkpoint or a byte-aware patch, as
``adapters/db.py`` describes. Every version is rebuilt from the new rows and compared with the
text it was stored as before its row is rewritten: any difference stops the upgrade.

Downgrade writes each row's original text back exactly: it rebuilds the text, which is the text
``json.dumps`` wrote, or reads it from ``sessions_snapshot_texts`` where the stored text was not
(rows written as ``jsonb`` before records moved to ``json``). It also removes the index rows
the upgrade added (listed in ``sessions_index_added``) for sessions older than
``sessions_index``: only a database that ran the unreleased first revision has those.
"""

import bisect
import hashlib
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import NoReturn

import sqlalchemy as sa
from alembic import context, op
from pydantic import JsonValue
from sqlalchemy.dialects import postgresql

revision: str = "9b2b58cd468b"
down_revision: str | Sequence[str] | None = "6d8066f6a0f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# --- frozen patch code: a copy of adapters/history.py when this revision was written ---
# This revision's behaviour is fixed here: it imports nothing from adapters/. The
# application reads what it wrote through the operation set (add, remove, replace,
# move), and two contract tests hold both directions. Never edit this block.

type Operation = dict[str, JsonValue]
type Patch = list[Operation]


def encoded(value: JsonValue) -> str:
    """``value`` as the ``json`` column stores it (SQLAlchemy's default ``json.dumps``)."""
    return json.dumps(value)


def patch_bytes(patch: Patch) -> int:
    """The encoded size of ``patch``, its paths included (the text is ASCII: one byte a char)."""
    return len(json.dumps(patch))  # as ``encoded`` would: a patch is a list of objects


def same(left: JsonValue, right: JsonValue) -> bool:
    """Equal as written: the same key order, and numbers and booleans in the same form."""
    if isinstance(left, dict):
        return (
            isinstance(right, dict)
            and list(left) == list(right)
            and all(same(left[key], right[key]) for key in left)
        )
    if isinstance(left, list):
        return (
            isinstance(right, list)
            and len(left) == len(right)
            and all(same(a, b) for a, b in zip(left, right, strict=True))
        )
    if isinstance(left, str) or isinstance(right, str):
        return left == right and type(left) is type(right)
    return type(left) is type(right) and encoded(left) == encoded(right)


def pointer(path: str, token: str | int) -> str:
    """``path`` extended by one RFC 6901 reference token."""
    text = str(token).replace("~", "~0").replace("/", "~1")
    return f"{path}/{text}"


def tokens(path: str) -> list[str]:
    return [part.replace("~1", "/").replace("~0", "~") for part in path.split("/")[1:]]


def replace(path: str, value: JsonValue) -> Operation:
    return {"op": "replace", "path": path, "value": value}


MAX_DEPTH = 32  # below this, a changed value is replaced whole: bounds the work of comparing


class OverBudgetError(Exception):
    """The edits being built have outgrown what replacing the value would cost."""


class Edits:
    """Operations under a byte budget, each charged as it is added (its path included)."""

    def __init__(self, budget: int) -> None:
        self.patch: Patch = []
        self.left = self.work = budget

    def charge(self, work: int) -> None:
        """Work that writes no bytes, such as moving list elements, under the same budget."""
        self.work -= work
        if self.work < 0:
            raise OverBudgetError

    def add(self, operation: Operation) -> None:
        self.extend([operation])

    def extend(self, operations: Patch) -> None:
        for operation in operations:
            self.left -= len(encoded(operation)) + 2  # the ", " that joins it to the next
            if self.left < 0:
                raise OverBudgetError
            self.patch.append(operation)


def object_operations(
    old: dict[str, JsonValue], new: dict[str, JsonValue], path: str, edits: Edits, depth: int
) -> bool:
    """Edits that keep ``new``'s key order, or ``False`` when only a replacement can."""
    kept = [key for key in old if key in new]
    added = [key for key in new if key not in old]
    if [key for key in new if key in old] != kept or list(new) != [*kept, *added]:
        return False
    for key in old:
        if key not in new:
            edits.add({"op": "remove", "path": pointer(path, key)})
    for key in kept:
        if not same(old[key], new[key]):
            at = pointer(path, key)
            edits.extend(difference(old[key], new[key], at, edits.left, depth + 1))
    for key in added:
        edits.add({"op": "add", "path": pointer(path, key), "value": new[key]})
    return True


MAX_PAIRS = 64  # per element of both sides: past this, values repeat too much to offer all
MAX_ALIGNED = 64  # the most insertions and removals an alignment of such a list looks for


def common(keys: list[str], pool: dict[str, list[int]]) -> list[tuple[int, int]]:
    """A longest common subsequence of the old and new elements, as (new, old) index pairs.

    Hunt and Szymanski's method: each new element offers the old ones equal to it, latest
    first, and a longest run of increasing old indexes among the offers is the subsequence.
    """
    ends: list[int] = []  # ends[k]: the smallest old index ending a common run of k + 1
    tails: list[int] = []  # the node that run ends with
    nodes: list[tuple[int, int, int]] = []  # (new index, old index, the node before it)
    for new_index, key in enumerate(keys):
        for old_index in reversed(pool.get(key, [])):
            place = bisect.bisect_left(ends, old_index)
            nodes.append((new_index, old_index, tails[place - 1] if place else -1))
            if place == len(ends):
                ends.append(old_index)
                tails.append(len(nodes) - 1)
            else:
                ends[place], tails[place] = old_index, len(nodes) - 1
    pairs: list[tuple[int, int]] = []
    node = tails[-1] if tails else -1
    while node >= 0:
        new_index, old_index, node = nodes[node]
        pairs.append((new_index, old_index))
    return pairs


def aligned(old: list[str], new: list[str], limit: int) -> list[tuple[int, int]] | None:
    """A longest common subsequence as (new, old) index pairs, if ``limit`` edits reach it.

    Myers' method: it costs the lists' length times the edits it needs, whatever repeats, so it
    suits lists whose values repeat a lot and change a little. ``None`` past ``limit``.
    """
    ends: dict[int, int] = {1: 0}  # on each diagonal (old minus new index), the furthest old
    trace: list[dict[int, int]] = []
    for edits in range(limit + 1):
        trace.append(dict(ends))
        for diagonal in range(-edits, edits + 1, 2):
            down = diagonal == -edits or (
                diagonal != edits and ends[diagonal - 1] < ends[diagonal + 1]
            )
            x = ends[diagonal + 1] if down else ends[diagonal - 1] + 1
            y = x - diagonal
            while x < len(old) and y < len(new) and old[x] == new[y]:
                x, y = x + 1, y + 1
            ends[diagonal] = x
            if x >= len(old) and y >= len(new):
                return traced(trace, len(old), len(new))
    return None


def traced(trace: list[dict[int, int]], x: int, y: int) -> list[tuple[int, int]]:
    """The diagonal runs of a Myers search, walked back from its end, as (new, old) pairs."""
    pairs: list[tuple[int, int]] = []
    for edits in range(len(trace) - 1, -1, -1):
        ends = trace[edits]
        diagonal = x - y
        down = diagonal == -edits or (
            diagonal != edits and ends.get(diagonal - 1, -1) < ends.get(diagonal + 1, -1)
        )
        before = diagonal + 1 if down else diagonal - 1
        start = ends[before]
        while x > start and y > start - before:
            x, y = x - 1, y - 1
            pairs.append((y, x))
        x, y = start, start - before
    return pairs


def matched(
    before: list[JsonValue], after: list[JsonValue]
) -> tuple[dict[int, int], list[int], list[int]]:
    """New elements that are old ones unchanged, by written form; and the rest of each side.

    Equal elements that kept their order are paired first, by a longest common subsequence,
    so repeated values that did not move stay in place: an edit to a list with repeats costs
    what it costs with distinct values. The rest of the equal ones pair in order, and move.
    When values repeat so much that the pairs offered pass ``MAX_PAIRS`` per element, the
    subsequence is found by alignment instead, as long as ``MAX_ALIGNED`` insertions and
    removals reach it; past that, equal values pair in order, which keeps the work linear.

    Returns the old index of each matched new index, then the unmatched old indexes and the
    unmatched new indexes, each in order.
    """
    olds = [encoded(value) for value in before]
    pool: dict[str, list[int]] = {}
    for index, key in enumerate(olds):
        pool.setdefault(key, []).append(index)
    keys = [encoded(value) for value in after]
    offered = sum(len(pool.get(key, ())) for key in keys)
    pairs = (
        common(keys, pool)
        if offered <= MAX_PAIRS * (len(before) + len(after))
        else aligned(olds, keys, MAX_ALIGNED)
    )
    found = dict(pairs or [])
    used = set(found.values())
    left = {
        key: [index for index in reversed(held) if index not in used] for key, held in pool.items()
    }
    for index, key in enumerate(keys):
        candidates = left.get(key)
        if index not in found and candidates:
            found[index] = candidates.pop()
    used = set(found.values())
    gone = [index for index in range(len(before)) if index not in used]
    return found, gone, [index for index in range(len(after)) if index not in found]


def increasing(ranks: list[int]) -> set[int]:
    """The ranks in a longest increasing run of ``ranks`` (not adjacent): they need not move."""
    tails: list[int] = []  # tails[k]: the index in ranks of the smallest end of a run of k + 1
    ends: list[int] = []  # the same ends' ranks, for the search
    links: list[int] = [-1] * len(ranks)
    for index, rank in enumerate(ranks):
        place = bisect.bisect_left(ends, rank)
        if place:
            links[index] = tails[place - 1]
        if place == len(tails):
            tails.append(index)
            ends.append(rank)
        else:
            tails[place], ends[place] = index, rank
    kept: set[int] = set()
    index = tails[-1] if tails else -1
    while index >= 0:
        kept.add(ranks[index])
        index = links[index]
    return kept


def nearby(values: list[int], token: int, around: int) -> int:
    """Where ``token`` is in ``values``, searched outward from ``around``.

    The search costs about the distance to it, which is at most the elements its move shifts.
    """
    reach = 1
    while True:
        low, high = max(0, around - reach), min(len(values), around + reach)
        if token in values[low:high]:
            return values.index(token, low, high)
        if low == 0 and high == len(values):
            msg = f"{token} is not in the list"
            raise ValueError(msg)
        reach *= 2


def list_operations(
    old: list[JsonValue], new: list[JsonValue], path: str, edits: Edits, depth: int
) -> bool:
    """Edits past the common prefix and suffix: in place, then removals, additions and moves.

    New elements that are old ones unchanged are kept: those in a longest run already in order
    stay put and the rest move. The other elements are paired in order and edited in place, and
    what is left over is removed or added. So a write's patch is in proportion to what changed,
    whatever mix of reorder, edit, append and remove it holds. Each insert, removal or move is
    charged the elements its replay shifts, exactly as ``apply`` counts them: nothing at the end
    of the list, so a batch there costs only its own operations. Finding each element costs at
    most about what it is charged, so building the patch stays within the budget too.
    """
    shortest = min(len(old), len(new))
    start = 0
    while start < shortest and same(old[start], new[start]):
        start += 1
    end = 0
    while end < shortest - start and same(old[-1 - end], new[-1 - end]):
        end += 1
    before, after = old[start : len(old) - end], new[start : len(new) - end]
    found, gone, added = matched(before, after)
    for old_index, new_index in zip(gone, added, strict=False):  # edited in place
        at = pointer(path, start + old_index)
        edits.extend(difference(before[old_index], after[new_index], at, edits.left, depth + 1))
        found[new_index] = old_index
    kept = set(found.values())
    current = [index for index in range(len(before)) if index in kept]
    length = len(old)
    for old_index in reversed(gone[len(added) :]):
        edits.charge(length - (start + old_index) - 1)  # the elements after it shift
        edits.add({"op": "remove", "path": pointer(path, start + old_index)})
        length -= 1
    order = [found.get(new_index, -1 - new_index) for new_index in range(len(after))]
    still = increasing([token for token in order if token >= 0])
    previous = -1  # where in ``current`` the element before this one in ``after`` is now
    for place, token in enumerate(order):  # each in, after the one before it in ``after``
        if token in still:
            previous = current.index(token, previous + 1)
            continue
        if token < 0:  # a new element: those after it shift
            to = previous + 1
            edits.charge(length - (start + to))
            edits.add({"op": "add", "path": pointer(path, start + to), "value": after[place]})
            length += 1
        else:  # moved: those after it shift out, then those after its new place shift in
            source = nearby(current, token, previous + 1)
            current.pop(source)
            previous -= source <= previous
            to = previous + 1
            edits.charge(2 * length - (start + source) - (start + to) - 2)
            edits.add(
                {
                    "op": "move",
                    "from": pointer(path, start + source),
                    "path": pointer(path, start + to),
                }
            )
        current.insert(to, token)
        previous = to
    return True


def difference(
    old: JsonValue, new: JsonValue, path: str = "", limit: int = sys.maxsize, depth: int = 0
) -> Patch:
    """The operations that turn ``old`` into ``new`` at ``path``, the smaller of edit or replace.

    Edits are built under the replacement's size and abandoned as soon as they pass it, so the
    work is bounded by the values compared. Raises ``OverBudgetError`` when even the replacement
    passes ``limit``, which the caller's own budget set.
    """
    if same(old, new):
        return []
    whole = [replace(path, new)]
    size = patch_bytes(whole)
    nested = isinstance(old, dict) and isinstance(new, dict)
    listed = isinstance(old, list) and isinstance(new, list)
    if depth < MAX_DEPTH and (nested or listed):
        edits = Edits(min(limit, size))
        try:
            if isinstance(old, dict) and isinstance(new, dict):
                done = object_operations(old, new, path, edits, depth)
            elif isinstance(old, list) and isinstance(new, list):
                done = list_operations(old, new, path, edits, depth)
            else:
                done = False
        except OverBudgetError:
            done = False
        if done:
            return edits.patch
    if size > limit:
        raise OverBudgetError
    return whole


def parent_of(doc: JsonValue, path: str) -> tuple[JsonValue, str]:
    """The container ``path`` names a member of, and that member's last token."""
    parts = tokens(path)
    node = doc
    for part in parts[:-1]:
        if isinstance(node, dict):
            node = node[part]
        elif isinstance(node, list):
            node = node[int(part)]
        else:
            msg = f"Patch path {path!r} passes through a scalar"
            raise TypeError(msg)
    return node, parts[-1]


def apply(doc: JsonValue, patch: Patch) -> tuple[JsonValue, int]:
    """``patch`` applied to ``doc`` in place; the document and the list elements it shifted.

    ``patch`` itself is never changed, so a stored patch can be replayed again.

    The work of an insert or removal in a list is the elements after it, which move: a caller
    budgets on it, since a short patch can still move a long list.
    """
    shifted = 0
    for operation in patch:
        kind, path = operation.get("op"), operation.get("path")
        if not isinstance(path, str) or kind not in {"add", "remove", "replace", "move"}:
            msg = f"Unsupported patch operation {operation!r}"
            raise ValueError(msg)
        if kind == "move":
            shifted += moved(doc, operation.get("from"), path)
            continue
        value = operation.get("value")
        if isinstance(value, dict | list):  # a copy: later operations edit it in place
            value = json.loads(encoded(value))
        if not path:
            doc = value
            continue
        parent, last = parent_of(doc, path)
        if isinstance(parent, dict):
            if kind == "remove":
                del parent[last]
            else:
                parent[last] = value
        elif isinstance(parent, list):
            shifted += list_member(parent, int(last), str(kind), value)
        else:
            msg = f"Patch path {path!r} names a member of a scalar"
            raise TypeError(msg)
    return doc, shifted


def list_member(parent: list[JsonValue], index: int, kind: str, value: JsonValue) -> int:
    """One operation on ``parent[index]``; the elements it shifted."""
    if kind == "remove":
        del parent[index]
        return len(parent) - index
    if kind == "add":
        parent.insert(index, value)
        return len(parent) - index - 1
    parent[index] = value
    return 0


def moved(doc: JsonValue, source: JsonValue, path: str) -> int:
    """One element moved within its list (the only move a patch holds); the elements shifted."""
    if not isinstance(source, str):
        msg = f"A move names its source: {source!r}"
        raise TypeError(msg)
    parent, first = parent_of(doc, source)
    target, last = parent_of(doc, path)
    if not isinstance(parent, list) or target is not parent:
        msg = f"A move stays within one list: {source!r} to {path!r}"
        raise TypeError(msg)
    start, end = int(first), int(last)
    shifted = len(parent) - start - 1
    parent.insert(end, parent.pop(start))
    return shifted + len(parent) - end - 1


def step(old: JsonValue, new: JsonValue) -> tuple[Patch | None, int]:
    """The patch from ``old`` to ``new`` and the list elements its replay shifts.

    The patch is ``None`` when it would not rebuild ``new``'s exact text, or does not replay at
    all: the caller stores the version whole, so a write never fails for a patch.
    """
    patch = difference(old, new)
    try:
        rebuilt, shifted = apply(json.loads(encoded(old)), patch)
    except IndexError, KeyError, TypeError, ValueError:  # a generator fault: no patch
        return None, 0
    return (patch if encoded(rebuilt) == encoded(new) else None), shifted


def delta(old: JsonValue, new: JsonValue) -> Patch | None:
    """The patch from ``old`` to ``new`` if it rebuilds ``new``'s exact text, else ``None``."""
    return step(old, new)[0]


# --- end of frozen patch code ---
COLUMNS = [
    ("whole", sa.Boolean()),
    ("base", sa.Integer()),
    ("chain_bytes", sa.Integer()),
    ("chain_shift", sa.Integer()),
    ("title", sa.String()),
    ("state", sa.String()),
    ("events", sa.Integer()),
    ("revisions", sa.Integer()),
]
SPLIT = ("history", "revisions")
# NULL for a version whose original text is kept: the application then compares rebuilt rows.
DIGEST = ("lists_digest", sa.String())
# Offline SQL cannot rebuild and compare each version: it refuses a database that holds any.
ONLINE_ONLY = """DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM sessions_snapshots) THEN
        RAISE EXCEPTION 'Stored sessions are converted online only: run alembic without --sql';
    END IF;
END $$"""
JSON = postgresql.JSON(astext_type=sa.Text())
snapshots = sa.table(
    "sessions_snapshots",
    sa.column("sid", sa.String()),
    sa.column("version", sa.Integer()),
    sa.column("data", JSON),
    *(sa.column(name, kind) for name, kind in [*COLUMNS, DIGEST]),
)
index = sa.table(
    "sessions_index", sa.column("sid", sa.String()), sa.column("created_at", sa.DateTime())
)
events = sa.table(
    "sessions_events",
    sa.column("sid", sa.String()),
    sa.column("position", sa.Integer()),
    sa.column("data", JSON),
)
revisions = sa.table(
    "sessions_revisions",
    sa.column("sid", sa.String()),
    sa.column("number", sa.Integer()),
    sa.column("version", sa.Integer()),
    sa.column("data", JSON),
)
added = sa.table("sessions_index_added", sa.column("sid", sa.String()))
texts = sa.table(
    "sessions_snapshot_texts",
    sa.column("sid", sa.String()),
    sa.column("version", sa.Integer()),
    sa.column("text", sa.String()),
)


def fail(sid: str, version: int, why: str) -> NoReturn:
    msg = f"Cannot move history out of session {sid!r} at version {version}: {why}"
    raise RuntimeError(msg)


def obj(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        msg = "A stored record is a JSON object"
        raise TypeError(msg)
    return value


def items(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        msg = "A stored history or revision list is a JSON array"
        raise TypeError(msg)
    return value


def assemble(
    doc: dict[str, JsonValue], history: list[JsonValue], held: list[JsonValue]
) -> dict[str, JsonValue]:
    """A whole session record in the model's field order: revisions after content, history last."""
    record: dict[str, JsonValue] = {}
    for key, value in doc.items():
        record[key] = value
        if key == "content":
            record["revisions"] = held
    record.setdefault("revisions", held)
    record["history"] = history
    return record


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def lists_digest(history_text: str, revisions_text: str) -> str:
    """The digest of a version's history and revisions from their exact text.

    The same as the application's ``lists_digests`` gives for all of a version's lists.
    """
    return sha256(sha256(history_text) + sha256(revisions_text))


def text_of(connection: sa.Connection, sid: str, version: int) -> str:
    query = sa.select(sa.cast(snapshots.c.data, sa.Text())).where(
        snapshots.c.sid == sid, snapshots.c.version == version
    )
    return str(connection.scalar(query))


class Session:
    """One session's conversion, version by version, keeping only the version before."""

    def __init__(self, connection: sa.Connection, sid: str) -> None:
        self.connection, self.sid = connection, sid
        self.doc: dict[str, JsonValue] | None = None  # the previous version's document
        self.rebuilt: JsonValue = None  # the same, replayed from the rows written
        self.history: list[JsonValue] = []
        self.revisions: list[JsonValue] = []  # as rebuilt, contents included
        self.texts = {"history": "[]", "revisions": "[]"}  # the lists before, as JSON
        self.base = self.chain_bytes = self.chain_shift = 0

    def extend(self, version: int, key: str, new: list[JsonValue]) -> None:
        """``new`` starts with the list before, element for element as written.

        ``json.dumps`` joins elements with ``", "``, so the earlier list's text without its
        closing bracket is a prefix of the newer one's, followed by a separator or the end.
        """
        before, after = self.texts[key], encoded(new)
        head = before[:-1]
        follows = after[len(head) : len(head) + 1]
        if not after.startswith(head) or (before != "[]" and follows not in {",", "]"}):
            fail(self.sid, version, f"its {key} does not extend the version before's")
        self.texts[key] = after

    def convert(self, version: int, text: str) -> None:
        parsed = json.loads(text)
        if not isinstance(parsed, dict) or not set(SPLIT) <= parsed.keys():
            fail(self.sid, version, "it is not a whole session")
        record = obj(parsed)
        history, held = items(record["history"]), items(record["revisions"])
        self.extend(version, "history", history)
        self.extend(version, "revisions", held)
        doc = {key: value for key, value in record.items() if key not in SPLIT}
        self.write_history(version, doc, history, held)
        self.write_document(version, doc, history, held)
        self.read_back(version)
        # The session model fixes the order of these top-level keys: everything below them
        # must read back exactly, and the whole text too unless it is kept for downgrade.
        rebuilt = assemble(obj(self.rebuilt), self.history, self.revisions)
        if encoded(rebuilt) == text:  # the usual case: the whole text, exactly
            return
        if rebuilt.keys() != record.keys() or any(
            encoded(rebuilt[key]) != encoded(record[key]) for key in record
        ):
            fail(self.sid, version, "it does not rebuild to the text it was stored as")
        # Not the text json.dumps writes (a row stored as jsonb): kept for downgrade.
        row = {"sid": self.sid, "version": version, "text": text}
        self.connection.execute(sa.insert(texts).values(row))
        self.connection.execute(
            sa.update(snapshots)
            .where(snapshots.c.sid == self.sid, snapshots.c.version == version)
            .values(lists_digest=None)
        )

    def read_back(self, version: int) -> None:
        """This version as the application will read it: from the rows just written.

        Only what this version added is read, so the check stays linear in the session: the
        document replayed from its row, its new events and revisions, each in its place.
        """
        row = self.connection.execute(
            sa.select(snapshots.c.data, snapshots.c.whole).where(
                snapshots.c.sid == self.sid, snapshots.c.version == version
            )
        ).one()
        if row.whole:
            self.rebuilt = json.loads(encoded(row.data))
        else:
            self.rebuilt, _ = apply(self.rebuilt, [obj(op) for op in items(row.data)])
        added = sa.select(events.c.position, events.c.data).where(
            events.c.sid == self.sid, events.c.position > len(self.history)
        )
        for event in self.connection.execute(added.order_by(events.c.position)):
            if event.position != len(self.history) + 1:
                fail(self.sid, version, "its history was not written in order")
            self.history.append(event.data)
        content = obj(self.rebuilt).get("content")
        new = sa.select(revisions).where(
            revisions.c.sid == self.sid, revisions.c.number > len(self.revisions)
        )
        for held in self.connection.execute(new.order_by(revisions.c.number)):
            if held.number != len(self.revisions) + 1 or held.version != version:
                fail(self.sid, version, "its revisions were not written in order")
            data = dict(obj(held.data))
            if data.get("content") is None:
                data["content"] = json.loads(encoded(content))
            self.revisions.append(data)

    def write_history(
        self,
        version: int,
        doc: dict[str, JsonValue],
        history: list[JsonValue],
        held: list[JsonValue],
    ) -> None:
        start = len(self.history)
        for position, event in enumerate(history[start:], start + 1):
            row = {"sid": self.sid, "position": position, "data": obj(event)}
            self.connection.execute(sa.insert(events).values(row))
        shared = encoded(doc.get("content"))
        for number, raw in enumerate(held[len(self.revisions) :], len(self.revisions) + 1):
            data = dict(obj(raw))
            if encoded(data.get("content")) == shared:
                data["content"] = None
            row = {"sid": self.sid, "number": number, "version": version, "data": data}
            self.connection.execute(sa.insert(revisions).values(row))

    def write_document(
        self,
        version: int,
        doc: dict[str, JsonValue],
        history: list[JsonValue],
        held: list[JsonValue],
    ) -> None:
        size = len(encoded(doc))
        patch, shifted = (None, 0) if self.doc is None else step(self.doc, doc)
        added = 0 if patch is None else patch_bytes(patch)
        whole = (
            patch is None or self.chain_bytes + added >= size or self.chain_shift + shifted >= size
        )
        if whole:  # the document is replayed from the row written, in read_back
            self.base, self.chain_bytes, self.chain_shift = version, 0, 0
        else:
            self.chain_bytes += added
            self.chain_shift += shifted
        values = {
            "data": doc if whole else list(patch or []),
            "whole": whole,
            "base": self.base,
            "chain_bytes": self.chain_bytes,
            "chain_shift": self.chain_shift,
            "lists_digest": lists_digest(self.texts["history"], self.texts["revisions"]),
            "title": doc.get("title"),
            "state": doc.get("state"),
            "events": len(history),
            "revisions": len(held),
        }
        self.connection.execute(
            sa.update(snapshots)
            .where(snapshots.c.sid == self.sid, snapshots.c.version == version)
            .values(values)
        )
        self.doc = doc


def convert(connection: sa.Connection) -> None:
    sids = connection.scalars(sa.select(snapshots.c.sid).distinct().order_by(snapshots.c.sid))
    for sid in list(sids):
        query = sa.select(snapshots.c.version).where(snapshots.c.sid == sid)
        versions = list(connection.scalars(query.order_by(snapshots.c.version)))
        if connection.scalar(sa.select(index.c.sid).where(index.c.sid == sid)) is None:
            # A session older than the index: give it its row, created when it was.
            first = items(obj(json.loads(text_of(connection, sid, versions[0])))["history"])
            if not first:
                fail(sid, versions[0], "it has no history")
            at = datetime.fromisoformat(str(obj(first[0]).get("at")))
            connection.execute(sa.insert(index).values(sid=sid, created_at=at))
            connection.execute(sa.insert(added).values(sid=sid))
        session = Session(connection, sid)
        for version in versions:
            session.convert(version, text_of(connection, sid, version))


def restore(connection: sa.Connection) -> None:
    """Every row's document back to the whole session text it was stored as.

    Index rows the upgrade added go too. The events and revisions they hold rows of are dropped
    with their tables afterwards, so they are removed first: they reference the index.
    """
    kept = {
        (row.sid, row.version): row.text
        for row in connection.execute(sa.select(texts.c.sid, texts.c.version, texts.c.text))
    }
    sids = connection.scalars(sa.select(snapshots.c.sid).distinct().order_by(snapshots.c.sid))
    for sid in list(sids):
        history = [
            row.data
            for row in connection.execute(
                sa.select(events.c.data).where(events.c.sid == sid).order_by(events.c.position)
            )
        ]
        stored = list(
            connection.execute(
                sa.select(revisions).where(revisions.c.sid == sid).order_by(revisions.c.number)
            )
        )
        held: list[JsonValue] = []
        doc: JsonValue = None
        query = sa.select(snapshots).where(snapshots.c.sid == sid).order_by(snapshots.c.version)
        for row in list(connection.execute(query)):
            doc = json.loads(encoded(row.data)) if row.whole else apply(doc, row.data)[0]
            current = obj(doc)
            for revision in stored[len(held) : row.revisions]:
                data = dict(obj(revision.data))
                if data.get("content") is None:
                    data["content"] = json.loads(encoded(current["content"]))
                held.append(data)
            record = assemble(current, history[: row.events], held[: row.revisions])
            original = kept.get((sid, row.version))
            text = original if original is not None else encoded(record)
            update = sa.update(snapshots).where(
                snapshots.c.sid == sid, snapshots.c.version == row.version
            )
            connection.execute(update.values(data=sa.cast(sa.literal(text), JSON)))
    gone = sa.select(added.c.sid)
    connection.execute(sa.delete(events).where(events.c.sid.in_(gone)))
    connection.execute(sa.delete(revisions).where(revisions.c.sid.in_(gone)))
    connection.execute(sa.delete(index).where(index.c.sid.in_(gone)))


def upgrade() -> None:
    """Upgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "sessions_snapshot_texts",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("sid", "version", name=op.f("pk_sessions_snapshot_texts")),
    )
    op.create_table(
        "sessions_index_added",
        sa.Column("sid", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("sid", name=op.f("pk_sessions_index_added")),
    )
    op.create_table(
        "sessions_events",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSON(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["sid"],
            ["sessions_index.sid"],
            name=op.f("fk_sessions_events_sid_sessions_index"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sid", "position", name=op.f("pk_sessions_events")),
    )
    op.create_table(
        "sessions_revisions",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSON(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["sid"],
            ["sessions_index.sid"],
            name=op.f("fk_sessions_revisions_sid_sessions_index"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sid", "number", name=op.f("pk_sessions_revisions")),
    )
    for name, kind in [*COLUMNS, DIGEST]:
        op.add_column("sessions_snapshots", sa.Column(name, kind, nullable=True))
    if context.is_offline_mode():
        op.execute(ONLINE_ONLY)
    else:
        convert(op.get_bind())
    for name, kind in COLUMNS:
        op.alter_column("sessions_snapshots", name, existing_type=kind, nullable=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    if context.is_offline_mode():
        op.execute(ONLINE_ONLY)
    else:
        restore(op.get_bind())
    for name, _ in reversed([*COLUMNS, DIGEST]):
        op.drop_column("sessions_snapshots", name)
    op.drop_table("sessions_revisions")
    op.drop_table("sessions_events")
    op.drop_table("sessions_snapshot_texts")
    op.drop_table("sessions_index_added")
    # ### end Alembic commands ###
