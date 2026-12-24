"""Byte-aware JSON patches: a version is stored as the patch from the one before it.

A patch must rebuild the newer version's exact text (``json.dumps``, what the ``json`` column
stores): key order and number forms included. RFC 6902 cannot place a member inside an object, so
a reordered object is replaced whole, and a scalar whose written form changed is replaced too.
"""

import json
import random
import sys
from collections.abc import Callable

import pytest
from pydantic import JsonValue

from review_sessions.modules.sessions.adapters import history
from review_sessions.modules.sessions.adapters.history import (
    MAX_DEPTH,
    Edits,
    Patch,
    apply,
    delta,
    encoded,
    list_operations,
    patch_bytes,
    step,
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


def ids(count: int, width: int, prefix: str) -> list[JsonValue]:
    """``count`` distinct strings of exactly ``width`` characters each (``count`` fits in them)."""
    return [f"{prefix}{n:0{width - 1}d}" for n in range(count)]


TAIL = [
    pytest.param(length, width, batch, id=f"{length}-long-{width}-wide-{batch}-at-once")
    for length in (200, 1_000, 5_000)
    for width in (8, 36)
    for batch in (1, 20, 200)
    if batch < length
]


def tail_cost(base: list[JsonValue], batch: list[JsonValue], *, adding: bool) -> int:
    """The bytes a batch at the end of ``base`` costs as one operation per element."""
    if adding:
        ops: Patch = [
            {"op": "add", "path": f"/xs/{len(base) + n}", "value": value}
            for n, value in enumerate(batch)
        ]
    else:
        ops = [{"op": "remove", "path": f"/xs/{len(base) - 1 - n}"} for n in range(len(batch))]
    return patch_bytes(ops)


@pytest.mark.parametrize(("length", "width", "batch"), TAIL)
def test_a_batch_added_at_the_end_costs_what_it_adds(length: int, width: int, batch: int) -> None:
    """Nothing shifts at the end, so the list's length and its elements' width do not count."""
    base, extra = ids(length, width, "x"), ids(batch, width, "n")
    patch = roundtrip({"xs": base}, {"xs": [*base, *extra]})
    assert patch_bytes(patch) <= tail_cost(base, extra, adding=True), patch[:1]


@pytest.mark.parametrize(("length", "width", "batch"), TAIL)
def test_a_batch_removed_at_the_end_costs_what_it_removes(
    length: int, width: int, batch: int
) -> None:
    base = ids(length, width, "x")
    patch = roundtrip({"xs": base}, {"xs": base[: length - batch]})
    assert patch_bytes(patch) <= tail_cost(base, base[length - batch :], adding=False), patch[:1]


@pytest.mark.parametrize(
    ("width", "batch", "edited"), [(8, 20, True), (36, 20, True), (8, 200, False)]
)
def test_a_batch_in_the_middle_is_charged_what_it_shifts(
    width: int, batch: int, edited: bool
) -> None:
    """Each insert halfway along 5,000 elements shifts 2,500: kept while that fits the budget.

    Twenty shift 50,000, under the 60,000 bytes that replacing 8-character ids costs; two
    hundred shift 500,000, so the list is replaced.
    """
    base, extra = ids(5_000, width, "x"), ids(batch, width, "n")
    new = [*base[:2_500], *extra, *base[2_500:]]
    patch = roundtrip({"xs": base}, {"xs": new})
    whole: Patch = [{"op": "replace", "path": "/xs", "value": new}]
    assert (patch != whole) == edited, patch[:1]
    _, shifted = apply(json.loads(encoded({"xs": base})), patch)
    assert shifted == (batch * 2_500 if edited else 0)


@pytest.mark.parametrize("seed", range(300))
def test_the_generator_charges_what_the_applier_shifts(seed: int) -> None:
    """Every insert, removal and move is charged the elements its replay moves, no more."""
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    old: list[JsonValue] = [f"v{n}" for n in range(rng.randint(0, 60))]
    new = list(old)
    for number in range(rng.randint(1, 6)):
        kind = rng.choice(["append", "insert", "move", "remove", "swap"])
        if kind == "append":
            new.append(f"w{number}")
        elif kind == "insert":
            new.insert(rng.randrange(len(new) + 1), f"w{number}i")
        elif kind == "move" and new:
            new.insert(rng.randrange(len(new) + 1), new.pop(rng.randrange(len(new))))
        elif kind == "remove" and new:
            new.pop(rng.randrange(len(new)))
        elif kind == "swap" and len(new) > 1:
            a, b = rng.sample(range(len(new)), 2)
            new[a], new[b] = new[b], new[a]
    edits = Edits(sys.maxsize)
    assert list_operations(old, new, "", edits, 0)
    doc, shifted = apply(json.loads(encoded(old)), edits.patch)
    assert doc == new
    assert sys.maxsize - edits.work == shifted


@pytest.mark.parametrize(
    "bad",
    [
        [{"op": "remove", "path": "/xs/9"}],  # past the end
        [{"op": "add", "path": "/xs/x", "value": 1}],  # not an index
        [{"op": "move", "from": "/xs/0", "path": "/ys/0"}],  # out of its list
        [{"op": "copy", "from": "/xs/0", "path": "/xs/1"}],  # outside the stored format
    ],
)
def test_a_patch_that_cannot_replay_is_no_patch(
    monkeypatch: pytest.MonkeyPatch, bad: Patch
) -> None:
    """A generator fault never fails the write: the caller stores the version whole (X6)."""
    monkeypatch.setattr(history, "difference", lambda _old, _new: bad)
    assert step({"xs": [1], "ys": []}, {"xs": [], "ys": []}) == (None, 0)


def repeating(length: int, values: list[JsonValue], seed: int) -> list[JsonValue]:
    """``length`` elements drawn from ``values``, each repeated many times, in a fixed order."""
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    return [rng.choice(values) for _ in range(length)]


def far_swap(xs: list[JsonValue]) -> list[JsonValue]:
    """The tenth element and one halfway along swapped, picked so that they differ."""
    new = list(xs)
    other = next(n for n in range(len(xs) // 2, len(xs)) if encoded(xs[n]) != encoded(xs[10]))
    new[10], new[other] = new[other], new[10]
    return new


def moved_across_removals(xs: list[JsonValue]) -> list[JsonValue]:
    """The tenth element moved near the end, past three removed from near the end."""
    new = list(xs)
    value = new.pop(10)
    del new[-30:-27]
    new.insert(len(new) - 5, value)
    return new


def edit_and_append(xs: list[JsonValue]) -> list[JsonValue]:
    return [*xs[:10], "edited", *xs[11:], "appended"]


EDITED = [
    pytest.param(far_swap, id="a far swap"),
    pytest.param(moved_across_removals, id="a move across removals"),
    pytest.param(edit_and_append, id="an edit and an append"),
]
REPEATS = [
    pytest.param([f"{n:02x}" for n in range(125)], id="each value about eight times"),
    pytest.param([True, None, 0, "a"], id="four values"),
]


@pytest.mark.parametrize("values", REPEATS)
@pytest.mark.parametrize("edit", EDITED)
def test_an_edit_to_a_list_with_repeats_costs_what_it_does_with_distinct_values(
    edit: Callable[[list[JsonValue]], list[JsonValue]], values: list[JsonValue]
) -> None:
    """Equal elements that did not move are kept in place, so repeats never cost more (X8)."""
    distinct: list[JsonValue] = ids(1_000, 4, "u")
    repeated = repeating(1_000, values, 7)
    unique = roundtrip({"xs": distinct}, {"xs": edit(distinct)})
    patch = roundtrip({"xs": repeated}, {"xs": edit(repeated)})
    assert len(patch) <= len(unique), patch[:4]
    assert patch_bytes(patch) <= 2 * patch_bytes(unique), patch[:4]
