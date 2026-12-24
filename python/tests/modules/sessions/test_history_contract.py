"""The stored patch format, held in both directions between migration and application.

Migration 9b2b58cd468b carries a frozen copy of the patch code. What it writes on upgrade, the
application must read; what the application writes afterwards, the revision's downgrade must
read. Either side may change its generator; neither may break the other's reading.
"""

import importlib
import itertools
import json
import random
from collections.abc import Callable
from types import ModuleType

import pytest
from pydantic import JsonValue

from review_sessions.modules.sessions.adapters import history
from tests.modules.sessions.test_history_patch import free_form, mutated

REVISION = "review_sessions.migrations.versions.9b2b58cd468b_move_history_and_revisions_out_of_"

type Step = Callable[[JsonValue, JsonValue], tuple[history.Patch | None, int]]
type Apply = Callable[[JsonValue, history.Patch], tuple[JsonValue, int]]


def frozen() -> ModuleType:
    return importlib.import_module(REVISION)


def frozen_step(old: JsonValue, new: JsonValue) -> tuple[history.Patch | None, int]:
    patch, shifted = frozen().step(old, new)
    return patch, shifted


def frozen_apply(doc: JsonValue, patch: history.Patch) -> tuple[JsonValue, int]:
    rebuilt, shifted = frozen().apply(doc, patch)
    return rebuilt, shifted


def items(count: int) -> list[JsonValue]:
    return [{"id": f"i{n}", "body": "b" * 200, "children": []} for n in range(count)]


def swapped(values: list[JsonValue], a: int, b: int) -> list[JsonValue]:
    changed = list(values)
    changed[a], changed[b] = changed[b], changed[a]
    return changed


def shapes() -> list[tuple[JsonValue, JsonValue]]:
    """Fixed edits the generators must handle: permutations and edits with appends."""
    base = items(10)
    reparented = json.loads(json.dumps(base))
    reparented[2]["children"] = ["i10"]
    return [
        ({"items": base}, {"items": swapped(base, 0, 9)}),
        ({"items": base}, {"items": [*reversed(base)]}),
        ({"items": base}, {"items": [*reparented, {"id": "i10", "body": "", "children": []}]}),
        ({"items": base}, {"items": [base[3], *base[:3], *base[4:8], base[9], base[8]]}),
    ]


def chain(seed: int) -> list[JsonValue]:
    rng = random.Random(seed)  # ruff: ignore[suspicious-non-cryptographic-random-usage] a seeded, repeatable test workload
    current: JsonValue = {"custom": free_form(rng), "items": [free_form(rng) for _ in range(3)]}
    versions = [current]
    for _ in range(40):
        following = json.loads(json.dumps(current))
        assert isinstance(following, dict)
        key = "custom" if rng.random() < 0.5 else "items"
        following[key] = mutated(rng, following[key])
        versions.append(following)
        current = following
    return versions


def pairs() -> list[tuple[JsonValue, JsonValue]]:
    found = shapes()
    for seed in range(20):
        versions = chain(seed)
        found.extend(itertools.pairwise(versions))
    return found


@pytest.mark.parametrize(
    ("writer", "reader"),
    [(frozen_step, history.apply), (history.step, frozen_apply)],
    ids=[
        "the revision writes, the application reads",
        "the application writes, the revision reads",
    ],
)
def test_each_side_reads_the_patches_the_other_writes(writer: Step, reader: Apply) -> None:
    for old, new in pairs():
        patch, _ = writer(old, new)
        assert patch is not None
        rebuilt, _ = reader(json.loads(json.dumps(old)), patch)
        assert json.dumps(rebuilt) == json.dumps(new)
        assert {operation["op"] for operation in patch} <= {"add", "remove", "replace", "move"}
