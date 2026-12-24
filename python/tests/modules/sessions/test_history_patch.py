"""Byte-aware JSON patches: a version is stored as the patch from the one before it.

A patch must rebuild the newer version's exact text (``json.dumps``, what the ``json`` column
stores): key order and number forms included. RFC 6902 cannot place a member inside an object, so
a reordered object is replaced whole, and a scalar whose written form changed is replaced too.
"""

import json
import random
import sys
import time
import tracemalloc
from collections import Counter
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


@pytest.mark.parametrize(
    ("length", "batch", "edited"), [(1_000, 10, True), (1_000, 20, False), (5_000, 20, False)]
)
def test_a_batch_at_the_head_is_kept_while_its_shifts_fit_the_list(
    length: int, batch: int, edited: bool
) -> None:
    """Each insert at the head shifts the whole list: ``batch * length`` against its bytes (Y3).

    Ten 8-character ids at the head of 1,000 shift 10,000, under the 12,000 bytes the list
    encodes to; twenty shift 20,000, so the list (12 KB, or 60 KB at 5,000) is stored whole.
    """
    base, extra = ids(length, 8, "x"), ids(batch, 8, "n")
    new = [*extra, *base]
    patch = roundtrip({"xs": base}, {"xs": new})
    assert (not replaced(patch)) == edited, patch[:1]
    _, shifted = apply(json.loads(encoded({"xs": base})), patch)
    assert shifted == (batch * length if edited else 0)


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


def offered(old: list[JsonValue], new: list[JsonValue]) -> int:
    """The pairs that pairing ``new`` against ``old``'s equal elements would consider."""
    counts = Counter(encoded(value) for value in old)
    return sum(counts[encoded(value)] for value in new)


def charged(old: list[JsonValue], new: list[JsonValue]) -> int:
    """The pairs the charge counts: those beyond one per new element (N1)."""
    counts = Counter(encoded(value) for value in old)
    return sum(max(0, counts[encoded(value)] - 1) for value in new)


def budget(new: list[JsonValue]) -> int:
    """What replacing the list at ``/xs`` costs: every list edit's work and bytes stay under it."""
    return patch_bytes([{"op": "replace", "path": "/xs", "value": new}])


def replaced(patch: Patch) -> bool:
    return len(patch) == 1 and patch[0]["op"] == "replace" and patch[0]["path"] == "/xs"


class Paired:
    """Counts the candidate pairs ``common`` is handed, the work pairing does past its charge."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pairs = 0
        original = history.common

        def counted(keys: list[str], pool: dict[str, list[int]]) -> list[tuple[int, int]]:
            self.pairs += sum(len(pool.get(key, ())) for key in keys)
            return original(keys, pool)

        monkeypatch.setattr(history, "common", counted)


@pytest.mark.parametrize("values", REPEATS)
@pytest.mark.parametrize("edit", EDITED)
def test_a_list_with_repeats_is_patched_as_if_distinct_or_replaced_for_its_pairing(
    edit: Callable[[list[JsonValue]], list[JsonValue]], values: list[JsonValue]
) -> None:
    """Pairing repeats is paid for first: within the budget it costs what distinct values do.

    Past it the list is replaced, and only then: its middle, between the common prefix and
    suffix, offered more pairs beyond one per element than the replacement's bytes over
    ``PAIR_COST`` (Y1, Y4, N1).
    """
    distinct: list[JsonValue] = ids(1_000, 4, "u")
    repeated = repeating(1_000, values, 7)
    unique = roundtrip({"xs": distinct}, {"xs": edit(distinct)})
    new = edit(repeated)
    patch = roundtrip({"xs": repeated}, {"xs": new})
    shortest = min(len(new), len(repeated))
    start = next(n for n in range(shortest) if encoded(new[n]) != encoded(repeated[n]))
    end = next(
        (n for n in range(shortest - start) if encoded(new[-1 - n]) != encoded(repeated[-1 - n])),
        shortest - start,
    )
    middle = charged(repeated[start : len(repeated) - end], new[start : len(new) - end])
    if replaced(patch):
        assert history.PAIR_COST * middle > budget(new)
    else:
        assert len(patch) <= len(unique), patch[:4]
        assert patch_bytes(patch) <= 2 * patch_bytes(unique), patch[:4]


def near_swap(xs: list[JsonValue]) -> list[JsonValue]:
    """The tenth element and one forty later swapped, picked so that they differ."""
    new = list(xs)
    other = next(n for n in range(50, 100) if encoded(xs[n]) != encoded(xs[10]))
    new[10], new[other] = new[other], new[10]
    return new


def near_move(xs: list[JsonValue]) -> list[JsonValue]:
    """The tenth element moved sixty places on."""
    new = list(xs)
    new.insert(70, new.pop(10))
    return new


def edit_and_insert(xs: list[JsonValue]) -> list[JsonValue]:
    """The tenth element edited and a new one added eighty places on."""
    return [*xs[:10], "edited", *xs[11:90], "inserted", *xs[90:]]


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(near_swap, id="a near swap"),
        pytest.param(near_move, id="a near move"),
        pytest.param(edit_and_insert, id="an edit and an insert"),
    ],
)
def test_a_short_edit_to_a_list_with_repeats_costs_what_distinct_values_do(
    monkeypatch: pytest.MonkeyPatch, edit: Callable[[list[JsonValue]], list[JsonValue]]
) -> None:
    """Within 100 elements of 1,000 drawn from 125 values the pairing fits: it is paired (C4)."""
    paired = Paired(monkeypatch)
    repeated = repeating(1_000, [f"{n:02x}" for n in range(125)], 7)
    patch = roundtrip({"xs": repeated}, {"xs": edit(repeated)})
    assert paired.pairs > 0
    distinct: list[JsonValue] = ids(1_000, 4, "u")
    unique = roundtrip({"xs": distinct}, {"xs": edit(distinct)})
    assert not replaced(patch), patch[:2]
    assert len(patch) <= len(unique), patch[:4]
    assert patch_bytes(patch) <= 2 * patch_bytes(unique), patch[:4]


def edited_between(xs: list[JsonValue], span: int) -> list[JsonValue]:
    """The tenth element and the one ``span - 1`` after it changed: the middle is ``span`` long."""
    new = list(xs)
    new[10], new[10 + span - 1] = "edited-1", "edited-2"
    return new


def widest(xs: list[JsonValue]) -> int:
    """The longest middle whose pairing still fits the list's budget, found by bisection."""
    low, high = 2, len(xs) - 10
    while low < high:
        span = (low + high + 1) // 2
        new = edited_between(xs, span)
        fits = history.PAIR_COST * charged(xs[10 : 10 + span], new[10 : 10 + span]) <= budget(new)
        low, high = (span, high) if fits else (low, span - 1)
    return low


CAPPED = [
    pytest.param(length, values, span, id=f"{length}-long-{label}")
    for length, label, values, span in (
        (1_000, "125-values", [f"{n:02x}" for n in range(125)], 311),
        (1_000, "4-values", [True, None, 0, "a"], 52),
        (5_000, "125-values", [f"{n:02x}" for n in range(125)], 692),
        (5_000, "4-values", [True, None, 0, "a"], 114),
    )
]


@pytest.mark.parametrize(("length", "values", "span"), CAPPED)
def test_a_list_with_repeats_is_patched_at_its_pairing_budget_and_replaced_past_it(
    length: int, values: list[JsonValue], span: int
) -> None:
    """Two edited elements ``span`` apart: two replaces up to the budget, the list one past it.

    ``span`` is where the line falls (the module's "Known limits"), so a change to it is a
    change to a stated limit: 311 and 52 elements of 1,000 drawn from 125 and four values,
    692 and 114 of 5,000, once only the pairs beyond one per new element are charged (N1;
    250, 50, 635 and 112 before it).
    """
    xs = repeating(length, values, 7)
    assert widest(xs) == span
    at = roundtrip({"xs": xs}, {"xs": edited_between(xs, span)})
    assert [op["op"] for op in at] == ["replace", "replace"], at[:2]
    assert replaced(roundtrip({"xs": xs}, {"xs": edited_between(xs, span + 1)}))


LONG = [5_000, 25_000, 100_000]
TRACED = 16  # tracemalloc's peak per byte of both documents encoded: measured 11 to 13
# Only a hang fails this: the assertion is the pair count and the peak, which load cannot move.
SECONDS = {5_000: 10.0, 25_000: 30.0, 100_000: 120.0}  # measured 0.1, 0.8, 5.3 at load 150


@pytest.mark.parametrize("length", LONG)
def test_one_step_over_a_long_list_of_repeats_is_bounded_by_its_size(
    monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    """Each value about 125 times, first and last changed: no pairs, linear memory (Y1).

    The pairs on offer (about 80 million at 100,000) are counted from one pass over each side
    and charged before any are built, so the list is replaced without pairing it. Memory is
    measured with ``tracemalloc``: allocations, not the process's size, so a loaded machine
    does not move it. Before the charge this case took 1,230 MB at 100,000 elements.
    """
    paired = Paired(monkeypatch)
    old: list[JsonValue] = [n % (length // 125) for n in range(length)]
    new = [-1, *old[1:-1], -2]
    size = len(encoded({"xs": old})) + len(encoded({"xs": new}))
    tracemalloc.start()
    started = time.perf_counter()
    try:
        patch, _ = step({"xs": old}, {"xs": new})
        seconds = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert patch is not None
    assert replaced(patch)
    assert paired.pairs == 0
    assert peak <= TRACED * size, f"{peak / size:.1f} bytes per encoded byte"
    assert seconds <= SECONDS[length]


DISTINCT_TRACED = 48  # bytes per encoded byte of both documents: measured 37 at 100,000


def test_one_step_over_a_long_list_of_distinct_values_is_bounded_by_its_size() -> None:
    """100,000 distinct numbers, first and last changed: two replaces, memory linear (C2)."""
    old: list[JsonValue] = list(range(100_000))
    new = [-1, *old[1:-1], -2]
    size = len(encoded({"xs": old})) + len(encoded({"xs": new}))
    tracemalloc.start()
    try:
        patch, _ = step({"xs": old}, {"xs": new})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert patch is not None
    assert [(op["op"], op["path"]) for op in patch] == [
        ("replace", "/xs/0"),
        ("replace", "/xs/99999"),
    ]
    assert peak <= DISTINCT_TRACED * size, f"{peak / size:.1f} bytes per encoded byte"


DUPLICATE_TRACED = 53  # bytes per encoded byte of both documents: measured 41 at 100,000


def test_one_step_over_a_long_list_with_one_duplicate_pairs_within_its_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """100,000 distinct numbers, one written twice, first and last changed (N1 at size).

    The pairing that one duplicate turns on is free for one-to-one matches, so it runs: two
    replaces, never more pairs than new elements, and memory linear in the documents, a little
    above the distinct path's.
    """
    paired = Paired(monkeypatch)
    old: list[JsonValue] = [*range(50_000), 49_999, *range(50_001, 100_000)]
    new = [-1, *old[1:-1], -2]
    size = len(encoded({"xs": old})) + len(encoded({"xs": new}))
    tracemalloc.start()
    try:
        patch, _ = step({"xs": old}, {"xs": new})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert patch is not None
    assert [(op["op"], op["path"]) for op in patch] == [
        ("replace", "/xs/0"),
        ("replace", "/xs/99999"),
    ]
    assert 0 < paired.pairs <= len(new)
    assert peak <= DUPLICATE_TRACED * size, f"{peak / size:.1f} bytes per encoded byte"


@pytest.mark.parametrize("duplicate", [True, False])
def test_one_duplicate_among_short_elements_keeps_two_distant_edits_a_patch(
    duplicate: bool,
) -> None:
    """Only the pairs beyond one per new element are charged (N1): a one-to-one match is free.

    1,000 numbers, the first and last changed: with one value written twice the middle offers
    1,000 pairs, of which two are beyond one per element (the duplicate's two copies each meet
    both), so the list still takes two replaces, as it does without the duplicate.
    """
    old: list[JsonValue] = [*range(500), 499, *range(501, 1_000)] if duplicate else [*range(1_000)]
    new = [-1, *old[1:-1], -2]
    patch = roundtrip({"xs": old}, {"xs": new})
    assert [(op["op"], op["path"]) for op in patch] == [
        ("replace", "/xs/0"),
        ("replace", "/xs/999"),
    ]
    assert patch_bytes(patch) <= 120


def test_without_the_charge_a_long_list_of_repeats_would_be_paired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The charge is what keeps pairing off the long repeated list (N1's mutation check).

    With ``PAIR_COST`` at 0, 2,000 elements each repeated about 50 times, first and last
    changed, are paired; with the charge they are not (the bounded-step test above).
    """
    monkeypatch.setattr(history, "PAIR_COST", 0)
    paired = Paired(monkeypatch)
    old: list[JsonValue] = [n % 40 for n in range(2_000)]
    step({"xs": old}, {"xs": [-1, *old[1:-1], -2]})
    assert paired.pairs > 0


def test_one_duplicate_is_charged_only_where_it_repeats() -> None:
    """A single duplicate is charged for its own extra pairs, not for the whole list (N1).

    40 three-character strings with one written twice, the first and last changed: the new
    elements are offered 40 pairs, of which two are beyond one per element (the duplicate's two
    copies each meet both), so the charge is 16 of the 325 bytes replacing the list costs.
    """
    old: list[JsonValue] = [f"{n:03d}" for n in range(40)]
    old[20] = "019"
    new = ["aaa", *old[1:-1], "zzz"]
    assert offered(old, new) == 40
    assert history.PAIR_COST * charged(old, new) == 16
    assert budget(new) == 325
    patch = roundtrip({"xs": old}, {"xs": new})
    assert [(op["op"], op["path"]) for op in patch] == [("replace", "/xs/0"), ("replace", "/xs/39")]


def long_repeats(rng: random.Random, length: int, *, few: bool = False) -> list[JsonValue]:
    """``length`` elements from a pool of short values; ``few``: at most 18, so 30 repeat."""
    counts = [2, 4, 16] if few else [2, 4, 16, 125]
    pool: list[JsonValue] = [*(f"{n:02x}" for n in range(rng.choice(counts))), True, None]
    return [rng.choice(pool) for _ in range(length)]


def edited_window(rng: random.Random, xs: list[JsonValue], window: int) -> list[JsonValue]:
    """The first and last of ``window`` elements edited, and a few edits, removals, inserts and
    moves between them: the changed middle is the window, short enough to pair in the budget."""
    start = rng.randrange(len(xs) - window)
    part = ["first", *xs[start + 1 : start + window - 1], "last"]
    for number in range(rng.randint(1, 6)):
        at = rng.randrange(1, len(part) - 1)
        kind = rng.choice(["edit", "remove", "insert", "move"])
        if kind == "edit":
            part[at] = f"edit-{number}"
        elif kind == "remove" and len(part) > 4:
            part.pop(at)
        elif kind == "insert":
            part.insert(at, rng.choice(xs[:8]))
        else:
            part.insert(rng.randrange(1, len(part) - 1), part.pop(at))
    return [*xs[:start], *part, *xs[start + window :]]


def edited_repeats(rng: random.Random, xs: list[JsonValue]) -> list[JsonValue]:
    """Scattered edits, removals, inserts and moves, and sometimes a block appended."""
    new = list(xs)
    for number in range(rng.randint(1, 40)):
        kind = rng.choice(["edit", "remove", "insert", "move", "append"])
        if kind == "append":
            new.extend(rng.choice(xs) for _ in range(rng.randint(1, 50)))
        elif kind == "insert":
            new.insert(rng.randrange(len(new) + 1), rng.choice([*xs[:8], f"new-{number}"]))
        elif new and kind == "edit":
            new[rng.randrange(len(new))] = f"edit-{number}"
        elif new and kind == "remove":
            new.pop(rng.randrange(len(new)))
        elif new:
            new.insert(rng.randrange(len(new) + 1), new.pop(rng.randrange(len(new))))
    return new


@pytest.mark.parametrize("seed", range(40))
def test_long_lists_of_repeats_rebuild_exactly_and_pay_for_their_pairing(
    monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Seeded: 1,000 to 5,000 elements of few values, scattered edits (Y4).

    Every patch rebuilds the new text; pairing never considers more pairs than one per new
    element plus what the list's budget pays for at ``PAIR_COST`` each; and a patch is never
    larger than the list it edits.
    """
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    windowed = seed % 2 == 0  # half the seeds edit inside 30 elements, which pairs (C4)
    old = long_repeats(rng, rng.randint(1_000, 5_000), few=windowed)
    new = edited_window(rng, old, 30) if windowed else edited_repeats(rng, old)
    paired = Paired(monkeypatch)
    patch = roundtrip({"xs": old}, {"xs": new})
    # A pair per new element may be free (N1); every pair beyond those is paid for.
    assert history.PAIR_COST * max(0, paired.pairs - len(new)) <= budget(new)
    assert patch_bytes(patch) <= budget(new)
    if windowed:
        assert paired.pairs > 0


@pytest.mark.parametrize("fault", [IndexError, KeyError, TypeError, ValueError])
def test_a_generator_fault_stores_the_version_whole(
    monkeypatch: pytest.MonkeyPatch, fault: type[Exception]
) -> None:
    """A fault of these kinds inside generation, not only in replay, is no patch (Y7)."""

    def broken(_old: JsonValue, _new: JsonValue) -> Patch:
        raise fault

    monkeypatch.setattr(history, "difference", broken)
    assert step({"xs": [1]}, {"xs": []}) == (None, 0)


def element(rng: random.Random, kind: str, width: int) -> JsonValue:
    """An id, a scalar or a small record, as the stored lists hold them."""
    if kind == "id":
        return "".join(rng.choice("0123456789abcdef") for _ in range(width))
    if kind == "num":
        return rng.choice([rng.randint(0, 999), rng.random(), True, None])
    return {
        "id": element(rng, "id", width),
        "title": element(rng, "id", rng.randint(1, 12)),
        "n": rng.randint(0, 9),
        "tags": [element(rng, "id", 2) for _ in range(rng.randint(0, 3))],
    }


def listing(rng: random.Random, kind: str, width: int, length: int) -> list[JsonValue]:
    if length and rng.random() < 0.3:  # repeats: each value about eight times
        pool = [element(rng, kind, width) for _ in range(max(1, length // 8))]
        return [json.loads(encoded(rng.choice(pool))) for _ in range(length)]
    return [element(rng, kind, width) for _ in range(length)]


def reshaped(rng: random.Random, old: list[JsonValue], kind: str, width: int) -> list[JsonValue]:
    """One of the edits a write makes to a list, at a random place and size."""
    new: list[JsonValue] = json.loads(encoded(old))
    n, batch = len(new), rng.randint(1, 50)
    how = rng.choice(["add", "remove", "swap", "move", "edit", "move_and_remove"])
    at = rng.randint(0, n)
    if how == "add" or n < 2:
        return [*new[:at], *(element(rng, kind, width) for _ in range(batch)), *new[at:]]
    i, j = rng.randrange(n), rng.randrange(n)
    if how == "remove":
        return [*new[: min(i, j)], *new[max(i, j) :]]
    if how == "swap":
        new[i], new[j] = new[j], new[i]
    elif how == "edit":
        new[i] = element(rng, kind, width)
        new.append(element(rng, kind, width))
    else:
        value = new.pop(i)
        if how == "move_and_remove":
            del new[: rng.randint(0, 20)]
        new.insert(rng.randint(0, len(new)), value)
    return new


@pytest.mark.parametrize("seed", range(120))
def test_patches_over_stored_list_shapes_rebuild_the_exact_text(seed: int) -> None:
    """Seeded exactness fuzz: ids, scalars and records, distinct and repeated, inside a document.

    Each version is generated, replayed by ``apply`` and compared as text, and is never
    larger than replacing the document.
    """
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    kind, width = rng.choice(["id", "id", "obj", "num"]), rng.choice([2, 8, 36])
    items = listing(rng, kind, width, rng.choice([0, 1, 2, 3, 10, 50, 200, 1_000]))
    meta: dict[str, JsonValue] = {"title": "T", "nested": {"a": [1, 2, {"b": "c"}]}}
    old: dict[str, JsonValue] = {"meta": meta, "items": items}
    for _ in range(3):
        items = reshaped(rng, items, kind, width)
        new: dict[str, JsonValue] = {"meta": {**meta, "n": rng.randint(0, 3)}, "items": items}
        patch = roundtrip(old, new)
        assert patch_bytes(patch) <= patch_bytes([{"op": "replace", "path": "", "value": new}])
        old = new
