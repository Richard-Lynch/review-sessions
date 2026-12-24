"""The canonical form a retry is compared by (issue 37, option O1).

https://github.com/Richard-Lynch/review-sessions/issues/37
"""

import json
from typing import get_args

from pydantic import BaseModel, Field, JsonValue

from review_sessions.modules.sessions.adapters.commands import Alternative
from review_sessions.modules.sessions.application.canonical import (
    ITEM_COMMANDS,
    NULL_DEFAULTS,
    as_model,
    canonical,
    canonical_change,
)
from review_sessions.modules.sessions.domain.models import Data, Item


class Inner(BaseModel):
    x: int
    y: int


class Outer(BaseModel):
    first: str
    inner: Inner | None = None
    many: list[Inner] = Field(default_factory=list)
    free: Data = Field(default_factory=dict)
    renamed: int = Field(default=0, alias="Renamed")


class Left(BaseModel):
    a: int


class Right(BaseModel):
    b: int


class Either(BaseModel):
    one: Left | Right


def text(value: JsonValue) -> str:
    """``value`` as the receipt hashes it: key order counts."""
    return json.dumps(value)


def test_known_keys_come_in_field_order_at_every_depth() -> None:
    sent: JsonValue = {
        "many": [{"y": 2, "x": 1}],
        "inner": {"y": 4, "x": 3},
        "first": "f",
        "Renamed": 5,
    }
    assert text(canonical(Outer, sent)) == text(
        {"first": "f", "inner": {"x": 3, "y": 4}, "many": [{"x": 1, "y": 2}], "Renamed": 5}
    )


def test_a_free_form_value_keeps_the_order_sent() -> None:
    sent: JsonValue = {"free": {"b": 2, "a": {"d": 1, "c": 2}}, "first": "f"}
    assert text(canonical(Outer, sent)) == text(
        {"first": "f", "free": {"b": 2, "a": {"d": 1, "c": 2}}}
    )


def test_unknown_keys_follow_the_known_ones_in_the_order_sent() -> None:
    sent: JsonValue = {"zeta": 1, "first": "f", "alpha": 2}
    assert text(canonical(Outer, sent)) == text({"first": "f", "zeta": 1, "alpha": 2})


def test_no_value_is_coerced_added_or_dropped() -> None:
    sent: JsonValue = {"inner": None, "first": 1, "many": "not a list", "Renamed": "5"}
    out = canonical(Outer, sent)
    assert out == sent
    assert text(out) == text({"first": 1, "inner": None, "many": "not a list", "Renamed": "5"})


def test_a_union_of_several_models_is_left_as_sent() -> None:
    sent: JsonValue = {"one": {"b": 1, "a": 2}}
    assert text(canonical(Either, sent)) == text(sent)


def test_a_scalar_or_a_mismatched_shape_is_returned_as_is() -> None:
    assert canonical(Outer, "x") == "x"
    assert canonical(Outer, [1, 2]) == [1, 2]
    assert canonical(int, {"b": 1, "a": 2}) == {"b": 1, "a": 2}


def test_an_item_command_puts_the_items_own_fields_in_item_order() -> None:
    payload: Data = {
        "action": "add_item",
        "data": {"title": "t", "custom": {"b": 1, "a": 2}, "kind": "task"},
    }
    data = canonical_change(payload)["data"]
    assert isinstance(data, dict)
    order = list(Item.model_fields)
    assert list(data) == sorted(data, key=order.index)
    assert text(data["custom"]) == text({"b": 1, "a": 2})


def test_an_item_commands_null_is_kept_since_it_clears_a_field() -> None:
    payload: Data = {"action": "patch_item", "data": {"id": "T1", "body": None}}
    assert canonical_change(payload) == payload


def test_a_typed_null_default_is_dropped_and_a_value_kept() -> None:
    link: Data = {"id": "A", "relation": "related", "target": "B"}
    assert canonical_change({"action": "link", "data": link | {"position": None}}) == {
        "action": "link",
        "data": link,
    }
    kept: Data = {"action": "link", "data": link | {"position": 0}}
    assert canonical_change(kept) == kept


def test_a_required_null_is_not_a_default() -> None:
    member: Data = {"action": "member", "data": {"id": "u", "role": None}}
    assert canonical_change(member) == member


def test_the_null_defaults_are_the_command_models_own() -> None:
    """Every typed command's field that may be left out and defaults to null, and no other."""
    found: dict[str, frozenset[str]] = {}
    for alternative in get_args(Alternative.__value__):
        model = as_model(alternative.model_fields["data"].annotation)
        nulls = frozenset(
            name
            for name, field in (model.model_fields.items() if model else ())
            if not field.is_required() and field.default is None
        )
        for action in get_args(alternative.model_fields["action"].annotation):
            if nulls and action not in ITEM_COMMANDS:
                found[action] = nulls
    assert found == NULL_DEFAULTS
