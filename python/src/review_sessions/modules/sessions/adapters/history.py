"""Byte-aware JSON patches (RFC 6902 operations): how one stored version follows the one before.

A patch must rebuild the newer version's exact text as the ``json`` column stores it
(``json.dumps``): key order and the written form of every number included. RFC 6902 has no way to
say where in an object a member goes, so the generator is careful where that matters:

- an object whose shared keys changed order, or whose new keys do not all come last, is replaced
  whole (the smallest such object, never its parent);
- a scalar whose written form changed (``1`` and ``1.0``, ``0`` and ``false``) is replaced;
- a list is edited past its common prefix and suffix: elements that are still there unchanged
  are kept, those in a longest run already in order staying put and the rest moved; the others
  are paired in order and edited in place, and what is left over is removed or added, so a
  patch is in proportion to what changed, whatever mix of reorder, edit, append and remove.
  Elements that changed are paired by position: ``[A, B]`` to ``[N, A', B]`` edits ``A`` into
  ``N`` and adds ``A'`` whole, where a smaller patch would add ``N``. Commands with a list of
  records add at the end, so only a free-form list (``custom``, set by ``patch_item``) takes
  that shape, and it costs the edited element's patch plus the added one, never the list;
- a list whose values repeat pays for pairing them first (``PAIR_COST`` per candidate pair,
  against the budget below), and is replaced when that would pass the budget;
- wherever the operations would encode larger than the replacement value, the value is replaced;
  they are built under that budget and abandoned as soon as they pass it;
- a list edit whose inserts, removals and moves would shift more elements than that budget,
  counted as ``apply`` counts them, and any change deeper than ``MAX_DEPTH``, are replaced too:
  generating a patch costs a small multiple of the encoded values it compares, in time and in
  memory, and replaying one costs its own bytes plus the elements it shifts.

Known limits (each with a test in ``test_history_patch.py``):

- A list edit far from the end shifts what follows it: a batch of ``k`` inserts or removals at
  position ``i`` of ``n`` elements costs ``k * (n - i)`` of the budget, and once that passes the
  list's encoded bytes the list is stored whole. Ten 8-character ids at the head of 1,000 stay
  a patch, twenty do not (the list, about 12 KB; 60 KB at 5,000); twenty in the middle of 5,000
  stay one. A kept patch of that kind counts its shifts toward the chain's checkpoint (A2.2).
- Pairing a list with repeated values costs ``PAIR_COST`` per candidate pair in its changed
  middle (between the common prefix and suffix): the sum, over the new elements there, of how
  often each occurs among the old. Past the list's encoded bytes the list is stored whole, so
  the line moves with the list's bytes, and so with its values' length and how often each
  repeats. For a list with repeats, any two edits further apart than the line, and most moves,
  are stored as the whole list: an edit near the start plus an append, on 5,000 elements drawn
  from 125 two-character values, stores the list (about 30 KB) where distinct values store two
  operations (about 110 bytes). Two edits ``span`` elements apart stay a patch up to a span of
  250 in 1,000 elements drawn at random from 125 two-character strings (635 in 5,000), and 50
  in 1,000 drawn from four short scalars (112 in 5,000); other lengths and counts fall
  elsewhere. Lists that can repeat: labels, assignees, external, acceptance, proof, changes,
  files and anything under ``custom``. ``provided`` and ``cleared`` cannot (``presence_of``
  refuses a duplicate), nor can the link lists (evidence, children, blockers, related,
  depends_on). A list that passes the charge pays a further ``log2`` of its length in
  time: pairing is a binary search per candidate pair, so a list of long ids each written
  twice, which passes it easily, costs about ``2 * log2(n)`` steps per element.
- One repeated value is enough: the charge counts every pair offered, one-to-one matches
  included, so a single duplicate in an otherwise distinct list makes its middle cost about
  ``PAIR_COST`` per element. The list is stored whole when ``PAIR_COST`` times the pairs
  offered passes the bytes of replacing it, path and operation included: short elements in a
  long list cross that line, and the same elements in a short list, where the operation's own
  bytes count for more, do not. 1,000 numbers with one duplicate, the first and last changed,
  store about 4.9 KB where distinct ones store two replaces of about 100 bytes; 40
  three-character strings with one duplicate still store two replaces (320 against 325).
- A changed list without repeats costs time and memory in proportion to its length: one step
  over 100,000 distinct numbers with the first and last changed takes about 0.6 seconds and
  50 MB of allocations, against 0.3 seconds and 11 MB for 100,000 repeated ones.

The operation set is a stored format: rows hold patches made of ``add``, ``remove``,
``replace`` and ``move`` only, and migration 9b2b58cd468b carries its own frozen copy of this
code to read and write them. The generator may change, but it must never emit any other
operation, since a downgrade could not read it; ``apply`` must keep reading all four.

``delta`` checks the result byte for byte and returns ``None`` when it does not hold, so the caller
stores the version whole instead: a write never fails for a patch.
"""

import bisect
import json
import sys

from pydantic import JsonValue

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


PAIR_COST = 8  # what pairing a list with repeats charges per candidate pair, in budget bytes


def common(keys: list[str], pool: dict[str, list[int]]) -> list[tuple[int, int]]:
    """A longest common subsequence of the old and new elements, as (new, old) index pairs.

    Hunt and Szymanski's method: each new element offers the old ones equal to it, latest
    first, and a longest run of increasing old indexes among the offers is the subsequence.
    For ``P`` pairs offered and ``L`` old elements it takes time ``O(P log L)`` (a binary search
    per pair) and memory ``O(P)`` (a node per pair); the caller has paid for ``P`` first.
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


def matched(
    before: list[JsonValue], after: list[JsonValue], edits: Edits
) -> tuple[dict[int, int], list[int], list[int]]:
    """New elements that are old ones unchanged, by written form; and the rest of each side.

    When no old value repeats, each new element has at most one equal old one and they pair
    directly. When values repeat, equal elements that kept their order are paired first, by a
    longest common subsequence, so repeats that did not move stay in place; the rest of the
    equal ones pair in order, and move. That pairing first charges ``PAIR_COST`` per pair the
    new elements are offered against the patch's budget, before any work that grows with
    them: past the budget the caller replaces the list, so its work and memory stay a small
    multiple of the list's encoded size.

    Returns the old index of each matched new index, then the unmatched old indexes and the
    unmatched new indexes, each in order.
    """
    pool: dict[str, list[int]] = {}
    for index, value in enumerate(before):
        pool.setdefault(encoded(value), []).append(index)
    keys = [encoded(value) for value in after]
    found: dict[int, int] = {}
    if len(pool) < len(before):  # some old value repeats
        edits.charge(PAIR_COST * sum(len(pool.get(key, ())) for key in keys))
        found = dict(common(keys, pool))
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
    found, gone, added = matched(before, after, edits)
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
    try:
        patch = difference(old, new)
        rebuilt, shifted = apply(json.loads(encoded(old)), patch)
    except IndexError, KeyError, TypeError, ValueError:  # a generator fault: no patch
        return None, 0
    return (patch if encoded(rebuilt) == encoded(new) else None), shifted


def delta(old: JsonValue, new: JsonValue) -> Patch | None:
    """The patch from ``old`` to ``new`` if it rebuilds ``new``'s exact text, else ``None``."""
    return step(old, new)[0]
