"""The canonical form a retry is compared by (issue 37, option O1).

https://github.com/Richard-Lynch/review-sessions/issues/37
"""

import json
from typing import Annotated, TypeAliasType, get_args, get_origin

from pydantic import BaseModel, Field, JsonValue

from review_sessions.modules.sessions.adapters.commands import Alternative
from review_sessions.modules.sessions.application.canonical import (
    ITEM_COMMANDS,
    NULL_DEFAULTS,
    as_model,
    canonical,
    canonical_change,
    free_form,
)
from review_sessions.modules.sessions.application.service import Package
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


class Loose(BaseModel):
    """A model beside a free-form arm: the value may be either, so its order is kept."""

    mapped: Inner | Data
    listed: Inner | list[str] = Field(default_factory=list)
    optional: Inner | None = None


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


def test_a_union_of_a_model_and_a_free_form_arm_is_left_as_sent() -> None:
    sent: JsonValue = {"mapped": {"y": 2, "x": 1}, "optional": {"y": 4, "x": 3}}
    assert text(canonical(Loose, sent)) == text(
        {"mapped": {"y": 2, "x": 1}, "optional": {"x": 3, "y": 4}}
    )
    assert as_model(Inner | Data) is None
    assert as_model(Inner | list[str]) is None
    assert as_model(Inner | list[Inner]) is Inner
    assert as_model(Inner | None) is Inner
    assert free_form(Data)
    assert free_form(list[str])
    assert free_form(Inner | Data)
    assert not free_form(list[Inner])
    assert not free_form(Inner | None)


def keyed(kind: object) -> bool:
    """Can a value of ``kind`` be a JSON object that is not a model? (No ``canonical`` helper.)"""
    if isinstance(kind, TypeAliasType):
        return keyed(kind.__value__)
    if get_origin(kind) is Annotated:
        return keyed(get_args(kind)[0])
    if kind is dict or get_origin(kind) is dict:
        return True
    if get_origin(kind) is list:  # a list of free-form values is free-form too
        return keyed(get_args(kind)[0])
    return any(keyed(arm) for arm in get_args(kind))


def free_fields(kind: object, seen: frozenset[type[BaseModel]] = frozenset()) -> set[str]:
    """The names of every free-form field reachable from ``kind``: walked on its own, so that a
    shape ``canonical`` does not follow shows up here as a difference."""
    if isinstance(kind, TypeAliasType):
        return free_fields(kind.__value__, seen)
    if get_origin(kind) is Annotated:
        return free_fields(get_args(kind)[0], seen)
    if get_origin(kind) is list:
        return free_fields(get_args(kind)[0], seen)
    found: set[str] = set()
    if isinstance(kind, type) and issubclass(kind, BaseModel) and kind not in seen:
        for name, field in kind.model_fields.items():
            if keyed(field.annotation):
                found.add(field.alias or name)
            else:
                found |= free_fields(field.annotation, seen | {kind})
    for arm in get_args(kind) if get_origin(kind) is not list else ():
        found |= free_fields(arm, seen)
    return found


def test_the_free_form_fields_are_the_ones_the_texts_name() -> None:
    """MODULE.md, the retry-key description and the recovery text name these six."""
    expected = {"custom", "fields", "definitions", "answers", "changed", "session_changed"}
    assert free_fields(Package) == expected
    assert free_fields(Item) == expected - {"changed", "session_changed"}
