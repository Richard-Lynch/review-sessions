"""Impact work grows with the content, never with its square.

Each test bounds a count of steps, not wall time: characters copied while splitting a line
into code spans, and the records diffed and parent maps built while computing impacts.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import SupportsIndex

import pytest

from review_sessions.modules.sessions.application import decisions
from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import Content, Item, Revision, Session
from tests.modules.sessions.conftest import OWNER

AT = datetime(2026, 1, 1, tzinfo=UTC)


COPIED = [0]  # characters copied out of a Counted line


class Counted(str):
    """A line that counts every character a slice of it copies."""

    __slots__ = ()

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        piece = super().__getitem__(key)
        COPIED[0] += len(piece)
        return piece


def test_splitting_a_line_into_code_spans_copies_only_its_pieces() -> None:
    """One long line of short spans: the work is its length, not its length times its spans."""
    line = Counted("`a` " * 5_000)
    COPIED[0] = 0
    pieces = decisions._spans(line)
    assert pieces is not None
    assert len(pieces) == 10_001
    assert COPIED[0] <= 2 * len(line)


def chain(size: int, body: str) -> Content:
    """Items each related to the next, so every question's scope reaches the end."""
    items = [
        Item(id=f"I{i}", title=f"Item {i}", body=body, related=[f"I{i + 1}"][: size - 1 - i])
        for i in range(size)
    ]
    return Content(title="Chain", items=items)


def chained(size: int, answered: int) -> Session:
    one, two = chain(size, "First."), chain(size, "Second.")
    events = [
        Response(seq=k + 1, at=AT, actor=OWNER, item_id=f"I{k}", revision=1, choice="accept")
        for k in range(answered)
    ]
    return Session(
        id="S1",
        title="Chain",
        state="published",
        members={OWNER.id: "owner"},
        content=two,
        revisions=[
            Revision(number=1, content=one, at=AT, actor=OWNER),
            Revision(number=2, content=two, at=AT, actor=OWNER),
        ],
        feedback={"events": [e.model_dump(mode="json") for e in events]},
    )


def counting[**P, R](
    monkeypatch: pytest.MonkeyPatch, name: str, real: Callable[P, R]
) -> list[None]:
    calls: list[None] = []

    def counted(*args: P.args, **kwargs: P.kwargs) -> R:
        calls.append(None)
        return real(*args, **kwargs)

    monkeypatch.setattr(decisions, name, counted)
    return calls


def test_impacts_diff_each_record_once_however_many_questions_reach_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    size, answered = 200, 50
    session = chained(size, answered)
    diffed = counting(monkeypatch, "fields", decisions.fields)
    indexed = counting(monkeypatch, "parents", decisions.parents)
    found = decisions.impacts(session)
    assert sum(i.status == "needs_review" for i in found.items) == answered
    # Each record is diffed once against the baseline, and once more for document changes.
    assert len(diffed) == 4 * size
    # One parent map per content per comparison: impact (two) and document changes (two).
    assert len(indexed) == 4


def test_a_long_citation_chain_is_walked_once() -> None:
    session = chained(3_000, 0)
    assert decisions.cited(session.content, "I0") == [f"I{i}" for i in range(3_000)]


def test_presence_lists_naming_no_field_or_repeating_one_cost_nothing() -> None:
    """Imported content may list any text: only real fields are compared, each once."""
    noisy = ["no_such_field", *(["scope"] * 5_000)]
    before = Content(title="T", items=[Item(id="T1", title="Lift")])
    after = Content(
        title="T", items=[Item(id="T1", title="Lift", scope="", provided=noisy, cleared=noisy)]
    )
    (change,) = decisions.compare("T1", before, after)
    assert (change.field, "(from missing to cleared)" in change.reason) == ("scope", True)
