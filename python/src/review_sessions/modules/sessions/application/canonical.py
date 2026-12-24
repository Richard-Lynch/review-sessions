"""A write's canonical input: the form a retry is compared by.

https://github.com/Richard-Lynch/review-sessions/issues/37 (option O1): an honest retry whose
typed keys arrive in another order is the same request, while a free-form value is still
compared as sent. Only key order inside typed objects is normalised, and an explicit null where
a typed command's field defaults to null; no value is coerced, added or otherwise dropped.
"""

import types
from typing import Annotated, TypeAliasType, Union, get_args, get_origin

from pydantic import BaseModel, JsonValue

from review_sessions.modules.sessions.domain.models import Data, Item

ITEM_COMMANDS = frozenset({"add_item", "patch_item"})
# A typed command's fields that default to null, so null and leaving them out are one request
# (test_canonical.py checks this against the command models of adapters/commands.py).
NULL_DEFAULTS: dict[str, frozenset[str]] = {
    "link": frozenset({"position"}),
    "unlink": frozenset({"position"}),
    "toggle_task": frozenset({"line"}),
}


def canonical(kind: object, value: JsonValue) -> JsonValue:
    """``value`` with each typed object's keys in its model's field order.

    A typed object is a dict whose type is a model: its known fields come first, in declaration
    order, each value made canonical by its field's type; then any unknown key, in the order
    sent (every model refuses unknown keys, so no write with one commits, and a request with
    one never equals a request without it). A free-form value is returned exactly as sent: a
    ``Data`` field (an item's ``custom``, a project's ``fields``, a form's ``definitions`` and
    ``answers``) and any other dict-typed field (a history event's ``changed`` and
    ``session_changed``), whose order is stored and exported. So is a scalar, a union with
    more than one model, and a union of a model with a free-form arm.
    """
    model = as_model(kind)
    if model is not None and isinstance(value, dict):
        known = {field.alias or name: field for name, field in model.model_fields.items()}
        ordered: dict[str, JsonValue] = {
            key: canonical(field.annotation, value[key])
            for key, field in known.items()
            if key in value
        }
        return ordered | {key: item for key, item in value.items() if key not in known}
    element = element_type(kind)
    if element is not None and isinstance(value, list):
        return [canonical(element, item) for item in value]
    return value


def canonical_change(payload: Data) -> Data:
    """A change command's payload as a retry compares it.

    An item command's own fields come in ``Item``'s order; a typed command drops the nulls
    that only restate a field's default.
    """
    action, data = payload.get("action"), payload.get("data")
    if not isinstance(action, str) or not isinstance(data, dict):
        return payload
    if action in ITEM_COMMANDS:
        return {**payload, "data": canonical(Item, data)}
    defaulted = NULL_DEFAULTS.get(action, frozenset())
    kept = {key: item for key, item in data.items() if not (key in defaulted and item is None)}
    return {**payload, "data": kept}


def unwrapped(kind: object) -> object:
    """``kind`` without type aliases and ``Annotated`` metadata."""
    while True:
        if isinstance(kind, TypeAliasType):
            kind = kind.__value__
        elif get_origin(kind) is Annotated:
            kind = get_args(kind)[0]
        else:
            return kind


def arms(kind: object) -> tuple[object, ...] | None:
    """A union's members, or None when ``kind`` is not a union."""
    origin = get_origin(kind)
    return get_args(kind) if origin is Union or origin is types.UnionType else None


def as_model(kind: object) -> type[BaseModel] | None:
    """The model ``kind`` names, alone or beside null; None for anything else."""
    kind = unwrapped(kind)
    members = arms(kind)
    if members is not None:
        if any(free_form(arm) for arm in members):
            return None  # the value may be the free-form arm: its order must not be lost
        models = [found for arm in members if (found := as_model(arm)) is not None]
        return models[0] if len(models) == 1 else None
    if isinstance(kind, type) and issubclass(kind, BaseModel):
        return kind
    return None


def free_form(kind: object) -> bool:
    """Is ``kind`` a dict, or a list whose elements are not a model, or a union holding one?"""
    kind = unwrapped(kind)
    members = arms(kind)
    if members is not None:
        return any(free_form(arm) for arm in members)
    if kind is dict or get_origin(kind) is dict:
        return True
    if get_origin(kind) is list:
        (element,) = get_args(kind)
        element = unwrapped(element)
        return not (isinstance(element, type) and issubclass(element, BaseModel))
    return False


def element_type(kind: object) -> object | None:
    """The element type of a list ``kind`` names, alone or beside null; None otherwise."""
    kind = unwrapped(kind)
    members = arms(kind)
    if members is not None:
        found = [element for arm in members if (element := element_type(arm)) is not None]
        return found[0] if len(found) == 1 else None
    if get_origin(kind) is list:
        (element,) = get_args(kind)
        return element
    return None
