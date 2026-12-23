"""The ``change_session`` command as typed alternatives, one per action, shared by REST and MCP.

OpenAPI and MCP discovery describe each action's payload and carry a working example, instead of
one ``{"action": str, "data": object}`` shape. Every alternative converts to the domain
``Command`` unchanged, so the service's own validation still runs and still has the last word.
"""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, WithJsonSchema

from review_sessions.modules.sessions.domain.backlog import PROTECTED, Link
from review_sessions.modules.sessions.domain.models import Command, Content, Item, Model

type Role = Literal["owner", "editor", "reviewer", "reader"]
SERVER_KEPT = frozenset({"cleared", "provided", "discussion"})


def _inline(node: JsonValue, defs: dict[str, JsonValue]) -> JsonValue:
    """``node`` with every local ``$ref`` replaced by its definition, so it can nest anywhere."""
    if isinstance(node, list):
        return [_inline(value, defs) for value in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        return _inline(defs[ref.removeprefix("#/$defs/")], defs)
    return {key: _inline(value, defs) for key, value in node.items() if key != "$defs"}


def item_fields_schema(*, patch: bool) -> dict[str, JsonValue]:
    """The JSON Schema of the item fields a caller may send to ``add_item`` or ``patch_item``."""
    whole = Item.model_json_schema()
    defs = whole.get("$defs", {})
    properties = whole.get("properties", {})
    if not isinstance(defs, dict) or not isinstance(properties, dict):
        msg = "Item's JSON Schema has no properties"
        raise TypeError(msg)
    hidden = (PROTECTED | SERVER_KEPT) - {"id"}
    fields: dict[str, JsonValue] = {
        name: _inline(spec, defs) for name, spec in properties.items() if name not in hidden
    }
    if patch:
        fields = {
            name: spec if name == "id" else {"anyOf": [spec, {"type": "null"}]}
            for name, spec in fields.items()
        }
    description = (
        "The item's id, then only the fields to change; null clears a field."
        if patch
        else "The new item's fields; id is optional (generated when absent, then immutable)."
    )
    schema: dict[str, JsonValue] = {
        "type": "object",
        "description": description,
        "properties": fields,
        "additionalProperties": False,
    }
    if patch:
        schema["required"] = ["id"]
    return schema


type ItemFields = Annotated[dict[str, JsonValue], WithJsonSchema(item_fields_schema(patch=False))]
type ItemPatch = Annotated[dict[str, JsonValue], WithJsonSchema(item_fields_schema(patch=True))]
ItemId = Annotated[str, Field(min_length=1, max_length=128)]


class NoData(Model):
    """This action takes no fields."""


class MemberData(Model):
    id: ItemId = Field(description="The actor to grant; null role removes them.")
    role: Role | None


class OrderData(Model):
    order: list[ItemId] = Field(description="Every item id exactly once, in the new order.")


class ItemRef(Model):
    id: ItemId


class TaskData(Model):
    id: ItemId
    index: int = Field(ge=0, description="Which task checkbox in the body, counting from 0.")
    line: str | None = Field(
        default=None,
        max_length=200_000,
        description=(
            "The task's whole line as you saw it, without its newline and keeping any trailing"
            " \\r. If given, the toggle happens only when the index resolves to exactly that"
            " line; a mismatch is refused, so a client whose parser disagrees fails closed."
        ),
    )


class DiscussData(Model):
    id: ItemId
    text: str = Field(min_length=1, max_length=50_000)


def _example(action: str, data: JsonValue) -> ConfigDict:
    """A working example of one alternative, shown in OpenAPI and MCP discovery."""
    return ConfigDict(json_schema_extra={"examples": [{"action": action, "data": data}]})


class Member(Model):
    """Grant, change or (role null) remove a member's role. Only the owner may."""

    model_config = _example("member", {"id": "cleo.reviewer", "role": "reviewer"})

    action: Literal["member"]
    data: MemberData


class Lifecycle(Model):
    """Publish the draft as the next revision, or revise, archive or reopen the session."""

    model_config = _example("publish", {})

    action: Literal["publish", "revise", "archive", "reopen"]
    data: NoData = Field(default_factory=NoData)


class Replace(Model):
    """Replace the draft's title, cards and references; items change only by item commands."""

    model_config = _example("replace", {"title": "Audio guide", "cards": [], "references": []})

    action: Literal["replace"]
    data: Content


class AddItem(Model):
    """Add one backlog item (children before their epic)."""

    model_config = _example(
        "add_item", {"id": "I1", "kind": "issue", "title": "Record the six stops"}
    )

    action: Literal["add_item"]
    data: ItemFields


class PatchItem(Model):
    """Change some fields of one item; an absent field is kept and null clears it."""

    model_config = _example("patch_item", {"id": "I1", "size": "L", "milestone": None})

    action: Literal["patch_item"]
    data: ItemPatch


class Reorder(Model):
    """Put every item in a new order."""

    model_config = _example("reorder_items", {"order": ["E1", "I1", "I2"]})

    action: Literal["reorder_items"]
    data: OrderData


class ItemState(Model):
    """Archive or restore one item; nothing is deleted."""

    model_config = _example("archive_item", {"id": "I2"})

    action: Literal["archive_item", "restore_item"]
    data: ItemRef


class ToggleTask(Model):
    """Tick or untick one task checkbox in an item's body."""

    model_config = _example("toggle_task", {"id": "I1", "index": 0, "line": "- [ ] Check the lift"})

    action: Literal["toggle_task"]
    data: TaskData


class Discuss(Model):
    """Add a discussion entry to one item."""

    model_config = _example("discuss", {"id": "I1", "text": "Is the studio booked?"})

    action: Literal["discuss"]
    data: DiscussData


class Relate(Model):
    """Link or unlink two items (children, blockers, related or evidence)."""

    model_config = _example("link", {"id": "E1", "relation": "children", "target": "I1"})

    action: Literal["link", "unlink"]
    data: Link


type Alternative = (
    Member
    | Lifecycle
    | Replace
    | AddItem
    | PatchItem
    | Reorder
    | ItemState
    | ToggleTask
    | Discuss
    | Relate
)
type ChangeCommand = Annotated[Alternative, Field(discriminator="action")]


def to_command(command: Alternative) -> Command:
    """The domain command: the action and exactly the fields the caller sent."""
    data = command.data
    sent = data if isinstance(data, dict) else data.model_dump(mode="json", exclude_unset=True)
    return Command(action=command.action, data=sent)
