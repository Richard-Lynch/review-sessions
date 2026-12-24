"""Byte-aware JSON patches: a version is stored as the patch from the one before it.

A patch must rebuild the newer version's exact text (``json.dumps``, what the ``json`` column
stores): key order and number forms included. RFC 6902 cannot place a member inside an object, so
a reordered object is replaced whole, and a scalar whose written form changed is replaced too.
"""

import json
import random

import pytest
from pydantic import JsonValue

from review_sessions.modules.sessions.adapters.history import (
    MAX_DEPTH,
    Patch,
    apply,
    delta,
    encoded,
    patch_bytes,
)


def rebuilt(old: JsonValue, patch: Patch) -> str:
    doc, _ = apply(json.loads(encoded(old)), patch)
    return encoded(doc)


def roundtrip(old: JsonValue, new: JsonValue) -> Patch:
    patch = delta(old, new)
    assert patch is not None
    assert rebuilt(old, patch) == encoded(new)
    return patch


def test_an_unchanged_document_is_an_empty_patch() -> None:
    doc: JsonValue = {"a": [1, {"b": "c"}], "d": None}
    assert roundtrip(doc, json.loads(encoded(doc))) == []


def test_a_changed_value_is_replaced_where_it_is() -> None:
    patch = roundtrip({"a": 1, "b": {"c": "x", "d": 2}}, {"a": 1, "b": {"c": "y", "d": 2}})
    assert patch == [{"op": "replace", "path": "/b/c", "value": "y"}]


@pytest.mark.parametrize(("before", "after"), [(1, 1.0), (1, True), (0, False), (1.0, 1)])
def test_a_scalar_whose_written_form_changed_is_replaced(
    before: JsonValue, after: JsonValue
) -> None:
    patch = roundtrip({"k": before}, {"k": after})
    assert patch == [{"op": "replace", "path": "/k", "value": after}]


def test_a_reordered_object_is_replaced_whole_and_only_that_object() -> None:
    old: JsonValue = {"items": [{"custom": {"x": 1, "y": 2}, "body": "long"}], "title": "t"}
    new: JsonValue = {"items": [{"custom": {"y": 2, "x": 1}, "body": "long"}], "title": "t"}
    patch = roundtrip(old, new)
    assert patch == [{"op": "replace", "path": "/items/0/custom", "value": {"y": 2, "x": 1}}]


def test_a_removed_then_added_key_moves_to_the_end() -> None:
    roundtrip({"a": 1, "b": 2, "c": 3}, {"a": 1, "c": 3, "b": 2})
    patch = roundtrip({"a": 1, "b": 2}, {"a": 1, "b": 2, "c": 3})
    assert patch == [{"op": "add", "path": "/c", "value": 3}]
    patch = roundtrip({"a": 1, "b": 2, "c": 3}, {"a": 1, "c": 3})
    assert patch == [{"op": "remove", "path": "/b"}]


def test_an_appended_entry_is_one_add_whatever_the_list_length() -> None:
    entries: list[JsonValue] = [{"text": f"entry {n}"} for n in range(500)]
    old: JsonValue = {"discussion": entries}
    new: JsonValue = {"discussion": [*entries, {"text": "new"}]}
    patch = roundtrip(old, new)
    assert patch == [{"op": "add", "path": "/discussion/500", "value": {"text": "new"}}]
    assert patch_bytes(patch) < 80


def test_keys_are_escaped_as_json_pointers() -> None:
    patch = roundtrip({"a/b": {"~c": 1}}, {"a/b": {"~c": 2}})
    assert patch == [{"op": "replace", "path": "/a~1b/~0c", "value": 2}]


def test_inserting_at_the_front_of_a_list_counts_the_shifted_elements() -> None:
    old: JsonValue = {"xs": list(range(1000))}
    new: JsonValue = {"xs": [-1, *range(1000)]}
    patch = roundtrip(old, new)
    assert patch == [{"op": "add", "path": "/xs/0", "value": -1}]
    _, shifted = apply(json.loads(encoded(old)), patch)
    assert shifted == 1000


def test_a_patch_larger_than_its_value_is_a_replace() -> None:
    xs: list[JsonValue] = [str(n) for n in reversed(range(50))]
    patch = roundtrip({"xs": [str(n) for n in range(50)]}, {"xs": xs})
    assert patch == [{"op": "replace", "path": "/xs", "value": xs}]


def test_a_new_root_type_replaces_the_document() -> None:
    assert roundtrip({"a": 1}, [1]) == [{"op": "replace", "path": "", "value": [1]}]


def free_form(rng: random.Random, depth: int = 0) -> JsonValue:
    pick = rng.randrange(7 if depth < 3 else 4)
    scalars: list[JsonValue] = [None, True, False, 0, 1, 1.0, -0.0, 2.5, "", "x", "é😀"]
    if pick < 4:
        return rng.choice(scalars)
    if pick < 5:
        return [free_form(rng, depth + 1) for _ in range(rng.randrange(4))]
    keys = rng.sample(["a", "b", "c", "d/e", "~f", "g"], rng.randrange(5))
    return {key: free_form(rng, depth + 1) for key in keys}


def edited_object(rng: random.Random, value: dict[str, JsonValue]) -> JsonValue:
    """Reorder, remove, move to the end, or edit inside one member."""
    keys = list(value)
    choice = rng.randrange(4)
    if choice == 0:
        rng.shuffle(keys)
        return {key: value[key] for key in keys}
    if choice in {1, 2}:
        moved = rng.choice(keys)
        kept = {key: value[key] for key in keys if key != moved}
        return kept if choice == 1 else {**kept, moved: value[moved]}
    key = rng.choice(keys)
    return {**value, key: mutated(rng, value[key])}


def permuted(rng: random.Random, value: list[JsonValue]) -> JsonValue:
    """A swap of two elements, a reversed run, or a shuffle; or an edit with an append."""
    changed = json.loads(encoded(value))
    assert isinstance(changed, list)
    choice = rng.randrange(4)
    if choice == 0 and len(changed) > 1:
        a, b = rng.sample(range(len(changed)), 2)
        changed[a], changed[b] = changed[b], changed[a]
    elif choice == 1:
        a = rng.randrange(len(changed))
        changed[a : a + 3] = changed[a : a + 3][::-1]
    elif choice == 2:
        rng.shuffle(changed)
    else:
        index = rng.randrange(len(changed))
        changed[index] = mutated(rng, changed[index])
        changed.append(free_form(rng))
    return changed


def edited_list(rng: random.Random, value: list[JsonValue]) -> JsonValue:
    """Remove, insert, or edit inside one element; or permute, or edit and append."""
    if rng.random() < 0.4:
        return permuted(rng, value)
    index = rng.randrange(len(value))
    choice = rng.randrange(3)
    middle = (
        [] if choice == 0 else [free_form(rng)] if choice == 1 else [mutated(rng, value[index])]
    )
    rest = value[index + 1 :] if choice != 1 else value[index:]
    return [*value[:index], *middle, *rest]


def mutated(rng: random.Random, value: JsonValue) -> JsonValue:
    """One random edit: reorder, remove, re-add, retype or replace somewhere inside."""
    if isinstance(value, dict) and value and rng.random() < 0.7:
        return edited_object(rng, value)
    if isinstance(value, list) and value and rng.random() < 0.7:
        return edited_list(rng, value)
    return free_form(rng)


@pytest.mark.parametrize("seed", range(40))
def test_random_edits_rebuild_every_version_byte_for_byte(seed: int) -> None:
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    current: JsonValue = {"custom": free_form(rng), "items": [free_form(rng) for _ in range(3)]}
    for _ in range(60):
        following = json.loads(encoded(current))
        assert isinstance(following, dict)
        following["custom" if rng.random() < 0.5 else "items"] = mutated(
            rng, following["custom" if rng.random() < 0.5 else "items"]
        )
        roundtrip(current, following)
        current = following


def test_a_patch_replays_the_same_twice() -> None:
    """Values the patch adds are copied in, so later operations do not edit the patch."""
    first = delta({"a": []}, {"a": [{"b": 1}]})
    second = delta({"a": [{"b": 1}]}, {"a": [{"b": 2}]})
    assert first is not None
    assert second is not None
    for _ in range(2):
        doc, _ = apply({"a": []}, first)
        doc, _ = apply(doc, second)
        assert doc == {"a": [{"b": 2}]}
    assert first == [{"op": "add", "path": "/a/0", "value": {"b": 1}}]


def test_edits_under_a_long_key_stop_at_the_size_of_the_replacement() -> None:
    """Every path repeats the key: past the replacement's size, the value is replaced."""
    key = "k" * 100_000
    old: JsonValue = {key: {str(n): n for n in range(1_000)}}
    new: JsonValue = {key: {str(n): n + 1 for n in range(1_000)}}
    patch = roundtrip(old, new)
    assert len(patch) == 1
    assert patch_bytes(patch) <= len(encoded(new)) + 40


def test_list_edits_that_move_more_than_the_list_holds_replace_it() -> None:
    xs: list[JsonValue] = [*range(10), *range(20, 1_000)]  # ten removed, 980 moved each
    patch = roundtrip({"xs": list(range(1_000))}, {"xs": xs})
    assert patch == [{"op": "replace", "path": "/xs", "value": xs}]


def test_a_change_deeper_than_the_limit_is_replaced_at_the_limit() -> None:
    def nested(depth: int, leaf: JsonValue) -> JsonValue:
        return leaf if depth == 0 else {"a": nested(depth - 1, leaf), "pad": "x" * 50}

    patch = roundtrip(nested(40, 1), nested(40, 2))
    assert len(patch) == 1
    assert patch[0]["path"] == "/a" * MAX_DEPTH


@pytest.mark.parametrize(("source", "target"), [(3, 7), (7, 3), (0, 9), (9, 0)])
def test_one_moved_element_is_one_move(source: int, target: int) -> None:
    items: list[JsonValue] = [{"id": n, "body": "b" * 100} for n in range(10)]
    reordered = list(items)
    reordered.insert(target, reordered.pop(source))
    patch = roundtrip({"items": items}, {"items": reordered})
    assert patch == [{"op": "move", "from": f"/items/{source}", "path": f"/items/{target}"}]


def long_list() -> list[JsonValue]:
    return [{"id": f"i{n}", "body": "b" * 150, "children": []} for n in range(200)]


def test_a_swap_of_two_distant_elements_is_two_moves() -> None:
    items = long_list()
    swapped = list(items)
    swapped[0], swapped[-1] = swapped[-1], swapped[0]
    patch = roundtrip({"items": items}, {"items": swapped})
    assert [operation["op"] for operation in patch] == ["move", "move"]


def test_an_edit_to_an_earlier_element_and_an_append_are_two_small_edits() -> None:
    items = long_list()
    adopted = json.loads(encoded(items))
    assert isinstance(adopted, list)
    parent = adopted[3]
    assert isinstance(parent, dict)
    parent["children"] = ["i200"]
    adopted.append({"id": "i200", "body": "", "children": []})
    patch = roundtrip({"items": items}, {"items": adopted})
    assert patch_bytes(patch) < 200, patch
    assert [operation["path"] for operation in patch] == ["/items/3/children/0", "/items/200"]
