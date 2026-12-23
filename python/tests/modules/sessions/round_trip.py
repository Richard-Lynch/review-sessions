"""Helpers: the museum fixture driven through one interface alone, exported, imported clean.

Over REST alone, and again over MCP alone: create the draft, add every museum item with the
fields the fixture sets, publish, answer, revise with one edit, publish, read impacts, export
and import. The imported content must equal the fixture field by field (with the one edit),
and equal the exported session's own view, so neither interface drops or reshapes a field.
"""

from collections.abc import Awaitable, Callable

from pydantic import JsonValue

from review_sessions.modules.sessions.domain.backlog import EDGES
from review_sessions.modules.sessions.domain.models import Content, Item
from tests.modules.sessions.conftest import OWNER, REVIEWER
from tests.modules.sessions.museum import museum

type Body = dict[str, JsonValue]
type Send = Callable[[str, str, Body], Awaitable[Body]]

EDITED = "task-kiosk"
TITLE = "Kiosk menu, with large type"
STAMPS = {"created_at", "updated_at"}  # set by the server on add and edit, never sent


def additions() -> tuple[list[Body], list[Body]]:
    """Each fixture item as add_item takes it (the fields it sets, minus stamps and edges),
    then the patches that link them, once every item they name is there."""
    added, linked = [], []
    for item in museum().items:
        fields = item.model_fields_set - STAMPS - {"provided"}
        added.append(item.model_dump(mode="json", include=fields - set(EDGES)))
        if edges := fields & set(EDGES):
            linked.append(item.model_dump(mode="json", include=edges | {"id"}))
    return added, linked


def expected() -> list[Body]:
    """The fixture as the server keeps it: the one edit, and the adder as each item's author."""
    found = []
    for item in museum().items:
        update: Body = {"author": item.author or OWNER.id}
        if item.id == EDITED:
            update["title"] = TITLE
        found.append(item.model_copy(update=update).model_dump(mode="json", exclude=STAMPS))
    return found


def items_of(view: Body) -> list[Body]:
    """A view's items as models dump them, without the server's stamps."""
    return without_stamps(Content.model_validate(view["content"]).model_dump(mode="json")["items"])


def without_stamps(items: object) -> list[Body]:
    assert isinstance(items, list)
    return [Item.model_validate(i).model_dump(mode="json", exclude=STAMPS) for i in items]


async def round_trip(send: Send) -> None:
    """``send(who, operation, body)``: who is "ada" or "cleo"; the operation names the tool."""
    content = museum()
    draft = content.model_copy(update={"items": []}).model_dump(mode="json")
    view = await send("ada", "create_session", {"content": draft, "retry_key": "rt-0"})
    sid = str(view["id"])
    keys = iter(range(1, 1_000))

    async def change(action: str, data: Body, who: str = "ada") -> Body:
        command: Body = {"action": action, "data": data}
        body: Body = {"version": view["version"], "retry_key": f"rt-{next(keys)}"}
        return await send(who, "change_session", {"sid": sid, **body, "command": command})

    async def act(action: str) -> Body:
        body: Body = {"version": view["version"], "retry_key": f"rt-{next(keys)}"}
        return await send("ada", "apply_action", {"sid": sid, "action": action, **body})

    view = await change("member", {"id": REVIEWER.id, "role": "reviewer"})
    added, linked = additions()
    for item in added:
        view = await change("add_item", item)
    for edges in linked:
        view = await change("patch_item", edges)
    view = await act("publish")
    answer: Body = {"version": view["version"], "retry_key": "rt-a", "revision": 1}
    feedback = answer | {"item_id": EDITED, "choice": "accept"}
    view = await send("cleo", "record_feedback", {"sid": sid, "feedback": feedback})
    view = await act("revise")
    view = await change("patch_item", {"id": EDITED, "title": TITLE})
    view = await act("publish")
    impacts = await send("cleo", "read_impacts", {"sid": sid})
    statuses = impacts["items"]
    assert isinstance(statuses, list)
    assert {i["item_id"]: i["status"] for i in statuses if isinstance(i, dict)}[EDITED] == (
        "needs_review"
    )
    source = await send("ada", "get_session", {"sid": sid})
    package = await send("ada", "export_package", {"sid": sid})
    copy = package | {"id": f"{sid}-copy"}
    imported = await send("ada", "import_package", {"package": copy, "retry_key": "rt-i"})
    for view in (source, imported):
        found = Content.model_validate(view["content"])
        assert (found.title, found.cards, found.references) == (
            content.title,
            content.cards,
            content.references,
        )
    got = items_of(imported)
    for want, have in zip(expected(), got, strict=True):
        differs = {k: (want[k], have.get(k)) for k in want if have.get(k) != want[k]}
        assert not differs, (want["id"], differs)
    assert got == items_of(source)


REST_ROUTES: dict[str, tuple[str, str]] = {
    "create_session": ("post", ""),
    "change_session": ("post", "/{sid}/change"),
    "apply_action": ("post", "/{sid}/{action}"),
    "record_feedback": ("post", "/{sid}/feedback"),
    "read_impacts": ("get", "/{sid}/impacts"),
    "get_session": ("get", "/{sid}"),
    "export_package": ("get", "/{sid}/package"),
    "import_package": ("post", "/import"),
}
