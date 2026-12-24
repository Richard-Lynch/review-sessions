"""Impact and feedback work grows with the content, never with its square.

Each test bounds a count of steps, not wall time: characters copied while splitting a line
into code spans, the records diffed and parent maps built while computing impacts, and the
records visited and copied while reading a session's feedback or validating a package's.
"""

import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import SupportsIndex

import pytest

from review_sessions.modules.sessions.application import decisions, feedback
from review_sessions.modules.sessions.domain.feedback import MAX_PAGE, Anchor, Response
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


VISITS = [0]  # records yielded while walking a Visited list


class Visited(list[Item]):
    """A content's item list that counts every record a walk over it visits."""

    def __iter__(self) -> Iterator[Item]:
        for record in super().__iter__():
            VISITS[0] += 1
            yield record


def counted_items(size: int, body: str) -> Content:
    content = Content(
        title="Many", items=[Item(id=f"I{i}", title=f"Item {i}", body=body) for i in range(size)]
    )
    content.items = Visited(content.items)
    return content


def anchored(size: int, revision: int) -> list[Response]:
    """One anchored comment on every item: each needs its record's field looked up."""
    return [
        Response(
            seq=k + 1,
            at=AT,
            actor=OWNER,
            item_id=f"I{k}",
            revision=revision,
            comment="Here.",
            comment_id=f"c{revision}-{k}",
            id=f"c{revision}-{k}",
            anchor=Anchor(field="body", start=0, end=4, quote="Take"),
        )
        for k in range(size)
    ]


def wrapped[**P, R](real: Callable[P, R], calls: list[None]) -> Callable[P, R]:
    def counted(*args: P.args, **kwargs: P.kwargs) -> R:
        calls.append(None)
        return real(*args, **kwargs)

    return counted


def copies(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Count whole-record copies (a record dumped to read one of its fields)."""
    made: list[None] = []
    monkeypatch.setattr(Item, "model_dump", wrapped(Item.model_dump, made))
    return made


@pytest.mark.parametrize("size", [100, 400])
def test_reading_feedback_visits_each_record_once_however_many_anchors(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    content = counted_items(size, "Take the stairs.")
    events = anchored(size, 1)
    session = Session(
        id="S1",
        title="Many",
        state="published",
        members={OWNER.id: "owner"},
        content=content,
        revisions=[Revision(number=1, content=content, at=AT, actor=OWNER)],
        feedback={"events": [e.model_dump(mode="json") for e in events]},
    )
    made = copies(monkeypatch)
    VISITS[0] = 0
    shown = feedback.visible(session, OWNER)
    assert all(e.anchor_status == "exact" for e in shown)
    assert VISITS[0] <= size  # one index per call, not one scan per anchor
    VISITS[0] = 0
    paged = feedback.page(session, OWNER, limit=MAX_PAGE)
    assert len(paged.events) == min(size, MAX_PAGE)
    assert VISITS[0] <= size
    assert not made  # the anchored field is read without copying its record


@pytest.mark.parametrize("size", [100, 400])
def test_validating_a_packages_feedback_visits_each_revisions_records_once(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    revisions = {n: counted_items(size, "Take the lift.") for n in (1, 2, 3)}
    events = [e for n in revisions for e in anchored(size, n)]
    events = [e.model_copy(update={"seq": k + 1}) for k, e in enumerate(events)]
    made = copies(monkeypatch)
    VISITS[0] = 0
    imported = feedback.imported_feedback(
        {"events": [e.model_dump(mode="json") for e in events]}, revisions=revisions
    )
    stored = imported["events"]
    assert isinstance(stored, list)
    assert len(stored) == 3 * size
    assert VISITS[0] <= 3 * size  # one index per revision, reused by every event
    assert not made


class CountedMatches:
    """Stands in for the container-marker pattern, counting every match attempt."""

    def __init__(self, real: re.Pattern[str]) -> None:
        self.real = real
        self.calls = 0

    def match(self, text: str, pos: int = 0) -> re.Match[str] | None:
        self.calls += 1
        return self.real.match(text, pos)


def test_a_line_of_markers_is_scanned_a_bounded_number_of_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """However long the run of markers, the scan stops at the nesting cap."""
    counted = CountedMatches(decisions._CONTAINER)
    monkeypatch.setattr(decisions, "_CONTAINER", counted)
    seen: list[int] = []
    for markers in (5_000, 20_000):
        counted.calls = 0
        assert decisions._container_code("> " * markers + "text")  # past the cap: kept exactly
        seen.append(counted.calls)
    assert seen[0] == seen[1] <= decisions.MAX_CONTAINER_DEPTH + 1


def slicing_scan(line: str) -> bool:
    """The scan as it was, re-slicing the rest of the line per marker: the parity reference."""
    rest = line.lstrip(" ")
    while (marker := decisions._CONTAINER.match(rest)) is not None and marker.end() > 0:
        if len(marker[2]) > decisions.CODE_INDENT:
            return True
        if not marker[2] and marker[1] != ">":
            return False
        rest = rest[marker.end() :]
    return False


@pytest.mark.parametrize(
    "line",
    [
        "plain text",
        "> quoted",
        ">      code in a quote",
        "> > >      code three deep",
        "- item",
        "-      code in an item",
        "1. step",
        "12)      code in a numbered item",
        "  > - 3.      deep code",
        "-x is text",
        "** is text",
        ">>>no spaces",
        "> " * 31 + "     code at depth 31",
        "> " * 31 + "text at depth 31",
        "> " * 32 + "text at the cap",
        # At most 32 real markers, whatever follows: text that only looks like a marker.
        "> " * 32 + "*a  b*",
        "> " * 32 + "-x",
        "> " * 32 + "**bold**",
        "> " * 32 + "1.5 m",
        "> " * 32 + "-      code at the cap",
        # Tabs after a marker, as the layout sees them (expanded to the code indent).
        ">\tquoted".expandtabs(decisions.CODE_INDENT),
        ">\t\tcode in a quote".expandtabs(decisions.CODE_INDENT),
        "-\t\tcode in an item".expandtabs(decisions.CODE_INDENT),
        # Ordered markers: nine digits is a marker, ten is text.
        "123456789. step",
        "123456789.      code in a long-numbered item",
        "1234567890. text",
        "1234567890.      text, not code",
        # A run of markers that ends the line.
        "> > >",
        ">",
        "- ",
        "> - 1. ",
        # Mixed markers near the cap.
        "> - " * 16 + "text",
        "> - " * 15 + "> 1.      code at depth 32",
        "> - " * 16 + "-x",
        "",
        "      top-level indent",
    ],
)
def test_ordinary_nested_lines_read_as_they_did(line: str) -> None:
    """Every line with at most ``MAX_CONTAINER_DEPTH`` real markers reads as it did."""
    assert decisions._container_code(line) == slicing_scan(line)


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("> " * 33 + "text", True),  # a 33rd real marker: compared exactly, as code is
        ("> - " * 16 + "> text", True),
        ("> " * 32 + "-x", False),  # no 33rd real marker: as before
        ("> " * 32 + "**bold**", False),
        ("> " * 32 + "1.5 m", False),
        ("> " * 32 + "", False),
    ],
)
def test_past_the_cap_a_line_is_compared_exactly(line: str, *, code: bool) -> None:
    """The one intended change: only a line with a 33rd real marker reads as code."""
    assert decisions._container_code(line) is code


@pytest.mark.parametrize("size", [100, 300])
def test_an_impacts_change_list_is_capped_and_counts_what_it_left_out(size: int) -> None:
    """Many answered questions over one long chain: each list stops at the cap, says how many
    it left out, and needs review exactly as before."""
    answered = 40
    session = chained(size, answered)
    found = decisions.impacts(session)
    one, two = session.revisions[0].content, session.revisions[1].content
    reviewed = [impact for impact in found.items if impact.status != "unanswered"]
    assert len(reviewed) == answered
    total = 0
    for impact in reviewed:
        full = decisions.compare(impact.item_id, one, two)
        assert impact.status == "needs_review"
        assert impact.changes == full[: decisions.MAX_IMPACT_CHANGES]
        assert impact.changes_omitted == len(full) - len(impact.changes)
        total += len(impact.changes)
    assert total <= answered * decisions.MAX_IMPACT_CHANGES  # whatever the chain's length


@pytest.mark.parametrize(("size", "omitted"), [(50, 0), (51, 1)])
def test_the_impact_cap_keeps_order_and_counts_at_its_boundary(size: int, omitted: int) -> None:
    """One question over ``size`` changed records: 50 kept in cited order, the rest counted."""
    session = chained(size, 1)
    one, two = session.revisions[0].content, session.revisions[1].content
    full = decisions.compare("I0", one, two)
    assert len(full) == size
    (impact,) = [i for i in decisions.impacts(session).items if i.item_id == "I0"]
    assert impact.status == "needs_review"
    assert impact.changes == full[:50]
    assert (len(impact.changes), impact.changes_omitted) == (50, omitted)


def test_an_impact_builds_only_the_changes_it_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changes past the cap are counted, not built: the work per question stays at the cap."""
    built = counting(monkeypatch, "_reason", decisions._reason)
    answered = 20
    session = chained(300, answered)
    found = decisions.impacts(session)
    reviewed = [i for i in found.items if i.status != "unanswered"]
    assert sum(i.changes_omitted for i in reviewed) > 0
    assert len(built) == sum(len(i.changes) for i in reviewed)
    assert len(built) <= answered * decisions.MAX_IMPACT_CHANGES
