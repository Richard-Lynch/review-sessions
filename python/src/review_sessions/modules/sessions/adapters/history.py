"""Byte-aware JSON patches (RFC 6902 operations): how one stored version follows the one before.

A patch must rebuild the newer version's exact text as the ``json`` column stores it
(``json.dumps``): key order and the written form of every number included. RFC 6902 has no way to
say where in an object a member goes, so the generator is careful where that matters:

- an object whose shared keys changed order, or whose new keys do not all come last, is replaced
  whole (the smallest such object, never its parent);
- a scalar whose written form changed (``1`` and ``1.0``, ``0`` and ``false``) is replaced;
- a list is edited past its common prefix and suffix: one ``move`` when a single element moved,
  else element by element when the lengths match,
  else by removing and inserting there;
- wherever the operations would encode larger than the replacement value, the value is replaced;
  they are built under that budget and abandoned as soon as they pass it;
- a list edit whose inserts and removals would move more elements than the list holds, and any
  change deeper than ``MAX_DEPTH``, are replaced too: generating and replaying a patch is linear
  in the values it compares.

The operation set is a stored format: rows hold patches made of ``add``, ``remove``,
``replace`` and ``move`` only, and migration 9b2b58cd468b carries its own frozen copy of this
code to read and write them. The generator may change, but it must never emit any other
operation, since a downgrade could not read it; ``apply`` must keep reading all four.

``delta`` checks the result byte for byte and returns ``None`` when it does not hold, so the caller
stores the version whole instead: a write never fails for a patch.
"""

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
        self.left = budget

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


def one_move(before: list[JsonValue], after: list[JsonValue], start: int) -> tuple[int, int] | None:
    """Where one element moved from and to, if that is all that changed.

    Past the common prefix and suffix, a single moved element is at one end of each side.
    """
    if len(before) != len(after) or not before[1:]:  # one element cannot move
        return None
    last = start + len(before) - 1
    pairs = zip(before[1:], after[:-1], strict=True)
    if same(before[0], after[-1]) and all(same(a, b) for a, b in pairs):
        return start, last
    pairs = zip(before[:-1], after[1:], strict=True)
    if same(before[-1], after[0]) and all(same(a, b) for a, b in pairs):
        return last, start
    return None


def list_operations(
    old: list[JsonValue], new: list[JsonValue], path: str, edits: Edits, depth: int
) -> bool:
    """Edits past the common prefix and suffix, or ``False`` when they would move too much.

    Each insert or removal moves every element after it, so those edits are kept only while the
    elements they move add up to no more than the list's length: replaying a patch is linear.
    """
    shortest = min(len(old), len(new))
    start = 0
    while start < shortest and same(old[start], new[start]):
        start += 1
    end = 0
    while end < shortest - start and same(old[-1 - end], new[-1 - end]):
        end += 1
    before, after = old[start : len(old) - end], new[start : len(new) - end]
    move = one_move(before, after, start)
    if move is not None:
        edits.add({"op": "move", "from": pointer(path, move[0]), "path": pointer(path, move[1])})
        return True
    if len(before) == len(after):
        for offset, (a, b) in enumerate(zip(before, after, strict=True)):
            if not same(a, b):
                at = pointer(path, start + offset)
                edits.extend(difference(a, b, at, edits.left, depth + 1))
        return True
    if (len(before) + len(after)) * end > max(len(old), len(new)):
        return False
    for offset in reversed(range(len(before))):
        edits.add({"op": "remove", "path": pointer(path, start + offset)})
    for offset, value in enumerate(after):
        edits.add({"op": "add", "path": pointer(path, start + offset), "value": value})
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

    The patch is ``None`` when it would not rebuild ``new``'s exact text.
    """
    patch = difference(old, new)
    rebuilt, shifted = apply(json.loads(encoded(old)), patch)
    return (patch if encoded(rebuilt) == encoded(new) else None), shifted


def delta(old: JsonValue, new: JsonValue) -> Patch | None:
    """The patch from ``old`` to ``new`` if it rebuilds ``new``'s exact text, else ``None``."""
    return step(old, new)[0]
