"""Content invariants and drafted work items, validated against the whole local graph."""

import re
from datetime import datetime
from graphlib import TopologicalSorter
from html import escape
from json import dumps
from typing import Literal, NoReturn

from pydantic import Field, JsonValue

from review_sessions.modules.sessions.domain.errors import InvalidError, UnknownError
from review_sessions.modules.sessions.domain.links import followable_url
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Command,
    Content,
    Data,
    Entry,
    Item,
    Model,
)

# Shared with the web reviewer, which must find the same tasks: ASCII digits only (Python's ``\d``
# matches every Unicode digit, JavaScript's only 0-9), lines split on "\n" alone, and a closing
# fence is the opening's character, at least as long, followed by nothing but spaces or tabs.
TASK = re.compile(r"^[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+\[([ xX])\]")
FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
CLOSING = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*\r?$")
LINK_LIMIT = 10
MAX_CONTENT_BYTES = 2_000_000
SIZES = frozenset({"XS", "S", "M", "L", "XL", "XXL"})
PROTECTED = frozenset(
    {
        "id",
        "author",
        "created_at",
        "updated_at",
        "archived",
        "discussion",
        "cleared",
        "provided",
    }
)
EDGES = ("children", "blockers", "related")


def fail(message: str) -> NoReturn:
    raise InvalidError(message)


def distinct(ids: list[str], what: str) -> set[str]:
    result = set(ids)
    if len(result) != len(ids):
        fail(f"Duplicate {what}")
    return result


def presence_of(item: Item, tracked: set[str]) -> None:
    """Refuse ``provided`` and ``cleared`` naming anything but an item field, twice, or in both.

    Only commands write them, and only with field names; an imported package could carry
    anything, so the boundary holds them to what presence means.
    """
    for name in (*item.provided, *item.cleared):
        if name not in tracked:
            fail(f"Unknown field in the presence of {item.id}: {name}")
    distinct(item.provided, f"provided field in {item.id}")
    distinct(item.cleared, f"cleared field in {item.id}")
    for name in sorted(set(item.provided) & set(item.cleared)):
        fail(f"Field both provided and cleared in {item.id}: {name}")


def acyclic(graph: dict[str, list[str]], what: str) -> None:
    try:
        TopologicalSorter(graph).prepare()
    except ValueError:
        fail(f"Cycle in {what}")


def validate(content: Content) -> None:
    """Reject what no draft may hold: duplicates, dangling or foreign links, cycles, oversize.

    Every link is a local ID of this content, so nothing can resolve into another session.
    """
    distinct([row.id for row in [*content.cards, *content.items, *content.references]], "ID")
    distinct([item.key for item in content.items if item.key], "item key")
    cards = {card.id for card in content.cards}
    items = {item.id for item in content.items}
    refs = {ref.id for ref in content.references}
    for card in content.cards:
        if not distinct(card.evidence, "evidence") <= refs:
            fail(f"Missing reference in {card.id}")
        if not distinct(card.depends_on, "dependency") <= (cards | items) - {card.id}:
            fail(f"Missing dependency in {card.id}")
    tracked = set(Item.model_fields) - PROTECTED
    for item in content.items:
        presence_of(item, tracked)
        if not distinct(item.evidence, "evidence") <= refs:
            fail(f"Missing reference in {item.id}")
        for edge in EDGES:
            if not distinct(getattr(item, edge), edge) <= items - {item.id}:
                fail(f"Invalid {edge} link in {item.id}")
    distinct([child for item in content.items for child in item.children], "parent")
    acyclic({card.id: card.depends_on for card in content.cards}, "dependencies")
    acyclic({item.id: item.children for item in content.items}, "children")
    acyclic({item.id: item.blockers for item in content.items}, "blockers")
    try:
        size = len(content.model_dump_json().encode())
    except ValueError:  # a lone surrogate in a JSON-valued field has no UTF-8 form
        fail("Text must be valid Unicode: no unpaired surrogates")
    if size > MAX_CONTENT_BYTES:
        fail("Content too large")


def parents(content: Content) -> dict[str, str]:
    return {child: item.id for item in content.items for child in item.children}


def same(left: object, right: object) -> bool:
    """Whether two JSON values are the same as exported: their serialised bytes are equal.

    Stricter than value equality on purpose: key order (at every level), list order and a
    number's form (``1``, ``1.0``, ``true``) all show in an export, so each counts as a change.
    While a session is published its content must be exactly its live revision's as exported,
    and this is the one comparison that decides it.
    """
    return dumps(left, ensure_ascii=False) == dumps(right, ensure_ascii=False)


def changed(before: Content, after: Content) -> dict[str, list[str]]:
    """Each added, removed or changed record ID with its changed fields (``parent`` included).

    A field that only changed presence (missing to empty, say) is reported under its own name.
    """
    rows = [*before.cards, *before.references, *before.items]
    old = {row.id: row.model_dump(mode="json") for row in rows}
    new = {
        row.id: row.model_dump(mode="json")
        for row in [*after.cards, *after.references, *after.items]
    }
    result = {key: ["added"] for key in new.keys() - old.keys()}
    result.update({key: ["removed"] for key in old.keys() - new.keys()})
    old_parents, new_parents = parents(before), parents(after)
    for key in old.keys() & new.keys():
        fields = {name for name, value in new[key].items() if not same(value, old[key].get(name))}
        for bookkeeping in ("provided", "cleared"):
            if bookkeeping in fields:
                # Presence is part of each field: report the fields whose presence changed under
                # their own names, never the bookkeeping list that records it.
                fields.discard(bookkeeping)
                fields.update(set(new[key][bookkeeping]) ^ set(old[key][bookkeeping]))
        if old_parents.get(key) != new_parents.get(key):
            fields.add("parent")
        if fields:
            result[key] = sorted(fields)
    return dict(sorted(result.items()))


def tasks(body: str) -> list[int]:
    """The offset of each task-list checkbox mark, skipping fenced code."""
    offsets: list[int] = []
    fence = ""
    position = 0
    for line in body.split("\n"):
        if fence:
            closing = CLOSING.match(line)
            if closing and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence):
                fence = ""
        elif opening := FENCE.match(line):
            fence = opening.group(1)
        elif task := TASK.match(line):
            offsets.append(position + task.start(1))
        position += len(line) + 1
    return offsets


def toggle(body: str, index: JsonValue, line: JsonValue = None) -> str:
    """Flip one checkbox; every other character is kept as it was.

    With ``line`` (the task's whole line as the client saw it), the flip happens only if the
    index resolves to exactly that line, so a client whose parser disagrees fails closed.
    """
    offsets = tasks(body)
    if type(index) is not int or not 0 <= index < len(offsets):
        fail("Unknown task index")
    offset = offsets[index]
    if line is not None:
        start = body.rfind("\n", 0, offset) + 1
        end = body.find("\n", offset)
        if body[start : len(body) if end < 0 else end] != line:
            fail("Task line does not match: refresh and toggle again")
    return body[:offset] + ("x" if body[offset] == " " else " ") + body[offset + 1 :]


def patched(current: Item, data: Data) -> Item:
    """``current`` with ``data`` applied: an absent field is kept, ``null`` clears it."""
    if PROTECTED.intersection(data):
        fail("Protected field")
    unknown = data.keys() - Item.model_fields.keys()
    if unknown:
        fail(f"Unknown field {min(unknown)}")
    values = current.model_dump()
    cleared = set(current.cleared)
    provided = set(current.provided)
    for name, value in data.items():
        if value is None:
            default = Item.model_fields[name].get_default(call_default_factory=True)
            values[name] = default
            cleared.add(name)
            provided.discard(name)
        else:
            values[name] = value
            cleared.discard(name)
            provided.add(name)
    values["cleared"] = sorted(cleared)
    values["provided"] = sorted(provided)
    return Item.model_validate(values)


def adopt(items: list[Item], parent: Item, at: datetime) -> None:
    """Detach ``parent``'s children from any previous parent: an item has one parent."""
    moved = set(parent.children)
    for item in items:
        if item.id != parent.id and moved.intersection(item.children):
            if item.archived:
                fail("Restore the previous parent first")
            item.children = [key for key in item.children if key not in moved]
            item.updated_at = at


class Link(Model):
    id: str
    relation: Literal["children", "blockers", "related", "evidence"]
    target: str
    position: int | None = Field(default=None, ge=0)


def presence(item: Item, name: str) -> Literal["missing", "empty", "set", "cleared"]:
    """Whether a field was never given, given empty, given a value, or explicitly cleared."""
    if name in item.cleared:
        return "cleared"
    if name not in item.provided:
        return "missing"
    value = getattr(item, name)
    return "empty" if value in ("", [], {}, None) else "set"


def find(content: Content, identity: JsonValue) -> Item:
    item = next((row for row in content.items if row.id == identity), None)
    if item is None:
        msg = "Unknown item"
        raise UnknownError(msg)
    return item


def link(content: Content, data: Data, at: datetime, *, add: bool) -> None:
    request = Link.model_validate(data)
    item = find(content, request.id)
    edges: list[str] = getattr(item, request.relation)
    if add:
        if request.target in edges:
            fail("Already linked")
        position = len(edges) if request.position is None else request.position
        if position > len(edges):
            fail(f"Invalid position: at most {len(edges)}")
        edges.insert(position, request.target)
        if request.relation == "children":
            adopt(content.items, item, at)
    elif request.target in edges:
        edges.remove(request.target)
    else:
        fail("Not linked")
    item.updated_at = at


def reorder(content: Content, data: Data) -> None:
    order = data.get("order")
    current = [item.id for item in content.items]
    if not isinstance(order, list) or sorted(map(str, order)) != sorted(current):
        fail("Order must list every item exactly once")
    index = {key: position for position, key in enumerate(map(str, order))}
    content.items.sort(key=lambda item: index[item.id])


def add_item(content: Content, actor: Actor, data: Data, at: datetime) -> None:
    """A new item; its local ID is generated unless the caller picks one (then immutable)."""
    if PROTECTED.intersection(data) - {"id"}:
        fail("Protected field")
    item = Item.model_validate(
        {
            **data,
            "author": actor.id,
            "created_at": at,
            "updated_at": at,
            "provided": sorted(data.keys() - {"id"}),
        }
    )
    content.items.append(item)
    if item.children:
        adopt(content.items, item, at)


def change_item(
    content: Content,
    current: Item,
    actor: Actor,
    command: Command,
    at: datetime,
    revision: int | None = None,
) -> Item:
    """One command on one existing item; returns the item as it now is.

    ``revision`` is the published revision live now (``None`` on a draft): a discussion entry is
    stamped with it.
    """
    data = {key: value for key, value in command.data.items() if key != "id"}
    match command.action:
        case "archive_item" | "restore_item":
            if data:
                fail("Unexpected fields")
            current.archived = command.action == "archive_item"
        case "patch_item":
            updated = patched(current, data)
            content.items[content.items.index(current)] = updated
            adopt(content.items, updated, at)
            return updated
        case "toggle_task":
            if not {"index"} <= data.keys() <= {"index", "line"}:
                fail("Expected task index")
            current.body = toggle(current.body, data["index"], data.get("line"))
        case "discuss":
            text = data.get("text")
            if data.keys() != {"text"} or not isinstance(text, str):
                fail("Expected discussion text")
            current.discussion.append(Entry(actor=actor, at=at, text=text, revision=revision))
        case _:
            fail("Unknown command")
    return current


def edit(
    content: Content, actor: Actor, command: Command, at: datetime, revision: int | None = None
) -> None:
    """Apply one item command to ``content`` in place (validation follows in the service).

    ``revision``: the published revision live now, or ``None`` on a draft (see ``change_item``).
    """
    data = dict(command.data)
    if command.action == "add_item":
        add_item(content, actor, data, at)
    elif command.action == "reorder_items":
        reorder(content, data)
    else:
        current = find(content, data.get("id"))
        if current.archived and command.action != "restore_item":
            fail("Archived item")
        if command.action in {"link", "unlink"}:
            link(content, data, at, add=command.action == "link")
        else:
            change_item(content, current, actor, command, at, revision).updated_at = at


class Filter(Model):
    """Item search: every given criterion must match."""

    kind: str | None = None
    label: str | None = None
    milestone: str | None = None
    status: str | None = None
    text: str | None = None
    archived: bool | None = False


def search(content: Content, query: Filter) -> list[Item]:
    def matches(item: Item) -> bool:
        needle = (query.text or "").casefold()
        return (
            (query.kind is None or item.kind == query.kind)
            and (query.label is None or query.label in item.labels)
            and (query.milestone is None or item.milestone == query.milestone)
            and (query.status is None or item.status == query.status)
            and (query.archived is None or item.archived == query.archived)
            and (not needle or needle in f"{item.key}\n{item.title}\n{item.body}".casefold())
        )

    return [item for item in content.items if matches(item)]


def criteria(item: Item, known: dict[str, Item]) -> dict[str, tuple[bool, str]]:
    """Each quality criterion: whether it passes, and its evidence or what is missing."""
    blockers = [known[key] for key in item.blockers if key in known]
    files_ok = item.file_count is not None and (
        item.file_count >= LINK_LIMIT
        or (
            len(set(item.files)) == item.file_count == len(item.files)
            and all(followable_url(path) for path in item.files)
        )
    )

    def text(name: str, value: str) -> tuple[bool, str]:
        return (True, f"{name}: {value}") if value.strip() else (False, f"Missing {name}")

    def items(name: str, values: list[str]) -> tuple[bool, str]:
        present = [value for value in values if value.strip()]
        return (True, f"{len(present)} {name}") if present else (False, f"Missing {name}")

    def number(name: str, value: int | None) -> tuple[bool, str]:
        return (True, f"{name}: {value}") if value else (False, f"Missing {name}")

    archived = [row.id for row in blockers if row.archived]
    bullets = [change for change in item.changes if change.strip()]
    return {
        "destination": text("destination", item.repository),
        "labels": items("labels", item.labels),
        "owner": text("owner", item.owner),
        "milestone": text("milestone", item.milestone),
        "status": text("status", item.status),
        "scope": text("scope", item.scope),
        "acceptance": items("acceptance criteria", item.acceptance),
        "proof": items("completion proof", item.proof),
        "dependencies": (
            (False, f"Archived blockers: {', '.join(archived)}")
            if archived
            else (True, ", ".join(row.id for row in blockers) or "No blockers")
        ),
        "changes": (
            (True, f"{len(bullets)} change bullets")
            if bullets and files_ok
            else (False, "Missing change bullets or a link for each file below ten files")
        ),
        "size": (
            (True, f"size: {item.size}")
            if item.size in SIZES
            else (False, "Missing or invalid size")
        ),
        "tokens": number("agent tokens", item.tokens),
        "minutes": number("active minutes", item.minutes),
    }


def score(item: Item, known: dict[str, Item]) -> Data:
    """A transparent score: stable criterion IDs, evidence, and what is missing."""
    checks = criteria(item, known)
    rows: list[JsonValue] = [
        {"id": f"C{index}", "name": name, "pass": ok, "evidence": evidence}
        for index, (name, (ok, evidence)) in enumerate(checks.items(), 1)
    ]
    missing: list[JsonValue] = [name for name, (ok, _) in checks.items() if not ok]
    return {
        "score": 100 * (len(checks) - len(missing)) // len(checks),
        "criteria": rows,
        "missing": missing,
        "exceptions": list(item.exceptions),
        "preview": escape(item.body),
    }


def totals(items: list[Item]) -> Data:
    """Direct estimates, each item counted once."""
    seen: dict[str, Item] = {item.id: item for item in items}
    direct = [item for item in seen.values() if item.accounting == "direct" and not item.archived]
    return {
        "items": len(direct),
        "minutes": sum(item.minutes or 0 for item in direct),
        "tokens": sum(item.tokens or 0 for item in direct),
    }


def subtree(indexed: dict[str, Item], root: Item) -> list[Item]:
    found = [root]
    for node in found:
        found.extend(indexed[key] for key in node.children if key in indexed)
    return found


def diagnostics(content: Content) -> list[JsonValue]:
    """Visible warnings for an incomplete draft (never a reason to lose data)."""
    archived = {item.id for item in content.items if item.archived}
    warnings: list[JsonValue] = []
    for item in content.items:
        for edge in EDGES:
            warnings.extend(
                f"{item.id} {edge} links archived {key}"
                for key in getattr(item, edge)
                if key in archived and item.id not in archived
            )
        warnings.extend(
            f"{item.id} links {key} with no explicit URL"
            for key in item.external
            if not followable_url(key)
        )
    return warnings


def report(content: Content) -> Data:
    """Per-item score, inverse edges and rolled-up direct estimates, plus diagnostics."""
    # One index and one pass for the inverse edges, not one per item: a report is O(items + edges)
    # apart from each item's subtree.
    parent = parents(content)
    known = {item.id: item for item in content.items}
    blocks: dict[str, list[str]] = {}
    linked: dict[str, list[str]] = {}
    for other in content.items:
        for key in dict.fromkeys(other.blockers):
            blocks.setdefault(key, []).append(other.id)
        for key in dict.fromkeys(other.related):
            linked.setdefault(key, []).append(other.id)
    rows: Data = {
        item.id: {
            **score(item, known),
            "parent": parent.get(item.id),
            "totals": totals(subtree(known, item)),
            "blocks": list(blocks.get(item.id, [])),
            "linked_from": list(linked.get(item.id, [])),
        }
        for item in content.items
    }
    milestones: Data = {
        name: totals([item for item in content.items if item.milestone == name])
        for name in sorted({item.milestone for item in content.items if item.milestone})
    }
    return {
        "items": rows,
        "totals": totals(content.items),
        "milestones": milestones,
        "diagnostics": diagnostics(content),
    }
