"""Byte-aware JSON patches (RFC 6902 operations): how one stored version follows the one before.

A patch must rebuild the newer version's exact text as the ``json`` column stores it
(``json.dumps``): key order and the written form of every number included. RFC 6902 has no way to
say where in an object a member goes, so the generator is careful where that matters:

- an object whose shared keys changed order, or whose new keys do not all come last, is replaced
  whole (the smallest such object, never its parent);
- a scalar whose written form changed (``1`` and ``1.0``, ``0`` and ``false``) is replaced;
- a list is edited past its common prefix and suffix: element by element when the lengths match,
  else by removing and inserting there;
- wherever the operations would encode larger than the replacement value, the value is replaced.

``delta`` checks the result byte for byte and returns ``None`` when it does not hold, so the caller
stores the version whole instead: a write never fails for a patch.
"""

import json

from pydantic import JsonValue

type Operation = dict[str, JsonValue]
type Patch = list[Operation]


def encoded(value: JsonValue) -> str:
    """``value`` as the ``json`` column stores it (SQLAlchemy's default ``json.dumps``)."""
    return json.dumps(value)


def patch_bytes(patch: Patch) -> int:
    """The encoded size of ``patch``, its paths included (the text is ASCII: one byte a char)."""
    return len(encoded(patch))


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


def object_operations(
    old: dict[str, JsonValue], new: dict[str, JsonValue], path: str
) -> Patch | None:
    """Edits that keep ``new``'s key order, or ``None`` when only a replacement can."""
    kept = [key for key in old if key in new]
    added = [key for key in new if key not in old]
    if [key for key in new if key in old] != kept or list(new) != [*kept, *added]:
        return None
    patch: Patch = [{"op": "remove", "path": pointer(path, key)} for key in old if key not in new]
    for key in kept:
        patch.extend(difference(old[key], new[key], pointer(path, key)))
    patch.extend({"op": "add", "path": pointer(path, key), "value": new[key]} for key in added)
    return patch


def list_operations(old: list[JsonValue], new: list[JsonValue], path: str) -> Patch:
    """Edits past the common prefix and suffix."""
    shortest = min(len(old), len(new))
    start = 0
    while start < shortest and same(old[start], new[start]):
        start += 1
    end = 0
    while end < shortest - start and same(old[-1 - end], new[-1 - end]):
        end += 1
    before, after = old[start : len(old) - end], new[start : len(new) - end]
    if len(before) == len(after):
        patch: Patch = []
        for offset, (a, b) in enumerate(zip(before, after, strict=True)):
            patch.extend(difference(a, b, pointer(path, start + offset)))
        return patch
    patch = [
        {"op": "remove", "path": pointer(path, start + offset)}
        for offset in reversed(range(len(before)))
    ]
    patch.extend(
        {"op": "add", "path": pointer(path, start + offset), "value": value}
        for offset, value in enumerate(after)
    )
    return patch


def difference(old: JsonValue, new: JsonValue, path: str = "") -> Patch:
    """The operations that turn ``old`` into ``new`` at ``path``, the smaller of edit or replace."""
    if same(old, new):
        return []
    patch: Patch | None = None
    if isinstance(old, dict) and isinstance(new, dict):
        patch = object_operations(old, new, path)
    elif isinstance(old, list) and isinstance(new, list):
        patch = list_operations(old, new, path)
    whole = [replace(path, new)]
    if patch is None or patch_bytes(patch) > patch_bytes(whole):
        return whole
    return patch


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
        if not isinstance(path, str) or kind not in {"add", "remove", "replace"}:
            msg = f"Unsupported patch operation {operation!r}"
            raise ValueError(msg)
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
            index = int(last)
            if kind == "remove":
                shifted += len(parent) - index - 1
                del parent[index]
            elif kind == "add":
                shifted += len(parent) - index
                parent.insert(index, value)
            else:
                parent[index] = value
        else:
            msg = f"Patch path {path!r} names a member of a scalar"
            raise TypeError(msg)
    return doc, shifted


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
