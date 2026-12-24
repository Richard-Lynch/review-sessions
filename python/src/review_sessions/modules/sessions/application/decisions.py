"""Decision impact, readiness, sign-off and the read-only handover.

Impact compares each answer's exact baseline revision with a later published revision, field by
field, over the question and everything it cites (evidence, dependencies, cited items with their
relationships and parent). Whitespace-only edits are layout, not material. A reference or record
the question does not cite never touches it.

A sign-off binds a human reviewer to one revision's manifest: every record in it with its fields
and digest, every relationship edge, every decision and every approved exception, serialized
deterministically (``canonical``) and hashed. A newer revision has no signature until signed
itself. Signing records approval; it grants no right to publish anywhere.
"""

import html
import json
import re
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from typing import Literal

from pydantic import JsonValue, TypeAdapter

from review_sessions.modules.sessions.application.feedback import (
    json_events,
    latest_answers,
    latest_revision,
    record_ids,
    revision_content,
    visible,
)
from review_sessions.modules.sessions.domain.backlog import report
from review_sessions.modules.sessions.domain.decisions import (
    CARD_EDGES,
    FULL_SCORE,
    HANDOVER_FORMAT,
    ITEM_EDGES,
    MANIFEST_FORMAT,
    MAX_IMPACT_CHANGES,
    PRESENCE,
    STATUSES,
    VOLATILE,
    Blocker,
    Change,
    HistoryPage,
    Impact,
    Impacts,
    QualityReport,
    Readiness,
    ReadinessCounts,
    Status,
    canonical,
    same_json,
    sha256,
    shown,
)
from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    MAX_PAGE,
    SIGNERS,
    AgentCannotSignError,
    AlreadySignedError,
    ApprovedException,
    ExceptionRecord,
    Response,
    RevisionClosedError,
    Signature,
    SignInput,
    load,
    store,
)
from review_sessions.modules.sessions.domain.links import followable_url
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Card,
    Content,
    Data,
    Item,
    Model,
    Reference,
    Role,
    Session,
)

PROSE = frozenset(
    {"title", "body", "recommendation", "alternatives", "excerpt", "scope", "acceptance", "proof"}
)
FENCE_MARKERS = ("```", "~~~")
BLOCK_MARKERS = ("-", "*", "+", "#", ">", "|", "=", "_", "[", ":")
# Inline HTML keeps its own whitespace (<pre>, <code>...): text holding a tag compares exactly.
_HTML_TAG = re.compile(r"<[A-Za-z/!?]")
# A container marker (quote, bullet, number) and the spaces after it.
_CONTAINER = re.compile(r"(>|[-*+]|\d{1,9}[.)])( *)")
CODE_INDENT = 4
# Quote and list markers read on one line: deeper than any real nesting, the line is compared
# exactly, as code is, so the cap can show more changes but never hide one.
MAX_CONTAINER_DEPTH = 32
type Break = Literal["spaces", "backslash"] | None  # how a paragraph line ends


def _structural(line: str) -> bool:
    """A Markdown line whose own line break or indentation carries meaning."""
    stripped = line.lstrip()
    indent = len(line) - len(stripped)
    numbered = re.match(r"\d{1,9}[.)]", stripped) is not None
    table = "|" in stripped  # a table row needs no leading pipe ("a | b", ":--|--:")
    # Any indentation can place a line in a list item or a quote, so its indent is kept.
    return indent > 0 or stripped.startswith(BLOCK_MARKERS) or numbered or table


_BACKTICK_RUN = re.compile(r"`+")


def _spans(line: str) -> list[tuple[str, bool]] | None:
    """The line split into (text, is_code) pieces; None if a backtick run is left unclosed.

    A code span opens with a run of backticks and closes at the next run of the same length.
    Linear in the line: its runs are found once, each opening finds its closing run through
    the list of runs of its length, and nothing but the pieces is copied.
    """
    runs = [run.span() for run in _BACKTICK_RUN.finditer(line)]
    of_length: dict[int, list[int]] = {}
    for index, (begin, end) in enumerate(runs):
        of_length.setdefault(end - begin, []).append(index)
    pieces: list[tuple[str, bool]] = []
    start = 0
    index = 0
    while index < len(runs):
        begin, end = runs[index]
        if begin and line[begin - 1] == "\\":
            return None  # an escaped backtick: fail closed rather than guess the spans
        same = of_length[end - begin]
        later = bisect_right(same, index)
        if later == len(same):
            return None
        index = same[later]
        pieces += [(line[start:begin], False), (line[begin : runs[index][1]], True)]
        start = runs[index][1]
        index += 1
    pieces.append((line[start:], False))
    return pieces


def _collapse(text: str) -> str | None:
    """Inner runs of spaces collapsed outside code spans, which are kept exactly."""
    pieces = _spans(text)
    if pieces is None:
        return None
    joined = "".join(piece if code else re.sub(r"[ \t]+", " ", piece) for piece, code in pieces)
    return joined.strip(" ")


def _container_code(line: str) -> bool:
    """Indented code inside a quote or list item: a marker followed by five or more spaces.

    The scan moves a position along the line (no slice per marker), and stops after
    ``MAX_CONTAINER_DEPTH`` markers: a line with a further real marker is treated as code
    (compared exactly), and any other line reads as it would without the cap.
    """
    position = len(line) - len(line.lstrip(" "))
    for _ in range(MAX_CONTAINER_DEPTH):
        marker = _CONTAINER.match(line, position)
        if marker is None or marker.end() == position:
            return False
        if len(marker[2]) > CODE_INDENT:
            return True
        if not marker[2] and marker[1] != ">":
            return False  # "-x" or "**" is text, not a list item
        position = marker.end()
    deeper = _CONTAINER.match(line, position)
    if deeper is None or deeper.end() == position:
        return False
    return bool(deeper[2]) or deeper[1] == ">"  # a real marker past the cap: compared exactly


def _code(line: str) -> bool:
    """Indented code, at the top level or inside a quote or list item (tabs expanded)."""
    return len(line) - len(line.lstrip()) >= CODE_INDENT or _container_code(line)


def _tidy(raw: str, line: str) -> str | None:
    """A structural line (``line`` is ``raw`` with tabs expanded, used only to measure it).

    Indentation is kept; code, indented or in a quote or list item, is kept exactly as written;
    otherwise spaces are collapsed.
    """
    indent = len(line) - len(line.lstrip())
    if _code(line):
        return raw
    body = _collapse(raw)
    if body is None:
        return None
    if raw.endswith("  "):
        body += "  "  # any hard break made of spaces is the same break; none is different
    return " " * indent + body.lstrip(" \t")


def _paragraph_line(line: str, tidied: str) -> tuple[str, Break]:
    """A plain paragraph line, tidied, with the hard line break (if any) that ends it."""
    if line.endswith("  "):
        return tidied, "spaces"
    if tidied.endswith("\\"):
        return tidied.removesuffix("\\"), "backslash"
    return tidied, None


def prose_layout(text: str) -> str:
    """Markdown prose with only provably cosmetic differences removed.

    Text holding a code fence or an HTML tag anywhere, an escaped backtick, or a backtick run
    that no run of the same length closes on its line, is compared exactly: getting those
    wrong would hide a real change, so it fails closed. Otherwise lists, headings (also
    underlined), quotes, tables, link definitions and indented lines keep their line breaks
    and indentation; code (indented, in a quote or list item, or in a span) is kept exactly as
    written, tabs included; a hard line break (two trailing spaces or a backslash) stays one.
    Only runs of spaces in other text, other trailing spaces, soft line breaks inside a plain
    paragraph and repeated blank lines outside code are normalised; blank lines after code are
    kept exactly, since they may be inside it. At most ``MAX_CONTAINER_DEPTH`` quote and list
    markers are read on one line; a line with a further marker is compared exactly, as code is.
    """
    if any(marker in text for marker in FENCE_MARKERS) or _HTML_TAG.search(text):
        return text
    out: list[str] = []
    paragraph: list[tuple[str, Break]] = []  # its lines, each with the break that ends it
    blanks: list[str] = []  # blank lines not yet written, exactly as written
    after_code = False  # the last line written was code

    def flush() -> None:
        if paragraph:
            *lines, (last, ending) = paragraph
            joined = "".join(text + ("\n" if kind else " ") for text, kind in lines)
            # A hard break ends a line inside a paragraph; at its end, a backslash shows as one.
            out.append(joined + last + ("\\" if ending == "backslash" else ""))
            paragraph.clear()

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.expandtabs(CODE_INDENT)
        if not line.strip():
            flush()
            blanks.append(raw)
            continue
        indent = len(line) - len(line.lstrip())
        # A line continuing an open paragraph stays in it, however it is indented (up to code).
        continues = bool(paragraph) and indent < CODE_INDENT and not _structural(line.lstrip())
        structural = _structural(line) and not continues
        tidied = _tidy(raw, line) if structural else _collapse(raw)
        if tidied is None:
            return text
        if blanks and out:
            out.extend(blanks if after_code else [""])
        blanks.clear()
        if structural:
            flush()
            out.append(tidied)
            after_code = _code(line)
        else:
            paragraph.append(_paragraph_line(raw, tidied))
            after_code = False
    flush()
    return "\n".join(out)


def layout(name: str, value: JsonValue) -> JsonValue:
    """The value as compared for impact: prose fields up to cosmetic layout, all else exactly."""
    if name not in PROSE:
        return value
    if isinstance(value, str):
        return prose_layout(value)
    if isinstance(value, list):
        return [prose_layout(v) if isinstance(v, str) else v for v in value]
    return value


type Record = Card | Reference | Item


def records(content: Content) -> dict[str, Record]:
    return {r.id: r for r in (*content.cards, *content.references, *content.items)}


def parents(content: Content) -> dict[str, str]:
    return {child: item.id for item in content.items for child in item.children}


def fields(record: Record, parent_of: Mapping[str, str]) -> dict[str, JsonValue]:
    """A record's comparable fields (exact source text), with an item's parent.

    ``parent_of`` is its content's ``parents``, built once by the caller for every record.
    """
    values: dict[str, JsonValue] = {
        k: v
        for k, v in record.model_dump(mode="json").items()
        if k not in VOLATILE and k not in PRESENCE and k != "id"
    }
    if isinstance(record, Item):
        values["parent"] = parent_of.get(record.id)
    return values


# The item fields a presence can name: imported lists may hold any text, compared never.
PRESENT_FIELDS = frozenset(Item.model_fields) - PRESENCE - VOLATILE - {"id"}


def presences(record: Record) -> dict[str, str]:
    """An item's fields given or cleared, each with its presence; any other field is missing.

    As ``backlog.presence`` decides it, over sets built once: a name that is no field, or is
    repeated, costs nothing.
    """
    if not isinstance(record, Item):
        return {}
    cleared, provided = set(record.cleared), set(record.provided)
    return {
        name: "cleared"
        if name in cleared
        else "empty"
        if getattr(record, name) in ("", [], {}, None)
        else "set"
        for name in (cleared | provided) & PRESENT_FIELDS
    }


def differing(
    a: Record, b: Record, fa: Mapping[str, JsonValue], fb: Mapping[str, JsonValue], *, laid: bool
) -> list[tuple[str, str]]:
    """Each field that differs in value (up to layout when ``laid``) or in presence.

    Paired with how its presence changed ("from missing to empty"), or "" when it did not.
    """
    pa, pb = presences(a), presences(b)
    found: list[tuple[str, str]] = []
    for name in sorted(fa.keys() | fb.keys() | pa.keys() | pb.keys()):
        x, y = fa.get(name), fb.get(name)
        valued = not same_json(layout(name, x), layout(name, y)) if laid else not same_json(x, y)
        was, now = pa.get(name, "missing"), pb.get(name, "missing")
        if valued or was != now:
            found.append((name, "" if was == now else f" (from {was} to {now})"))
    return found


def kind_of(record: Record) -> str:
    return (
        "card"
        if isinstance(record, Card)
        else "reference"
        if isinstance(record, Reference)
        else "item"
    )


def edges(record: Record) -> list[str]:
    names = (
        CARD_EDGES if isinstance(record, Card) else ITEM_EDGES if isinstance(record, Item) else ()
    )
    return [target for name in names for target in getattr(record, name)]


def cited(content: Content, root: str, index: Mapping[str, Record] | None = None) -> list[str]:
    """The question and everything it cites, transitively, in discovery order.

    Linear in the records and links reached; ``index`` is ``records(content)`` if the caller
    has it already.
    """
    known = records(content) if index is None else index
    found: dict[str, None] = {}  # insertion-ordered set
    queue = deque([root])
    while queue:
        node = queue.popleft()
        if node in found:
            continue
        found[node] = None
        if node in known:
            queue.extend(edges(known[node]))
    return list(found)


@dataclass(frozen=True)
class Indexed:
    """One revision's content with its records and parents, built once for every comparison."""

    content: Content
    records: dict[str, Record]
    parents: dict[str, str]


def indexed(content: Content) -> Indexed:
    return Indexed(content=content, records=records(content), parents=parents(content))


type Diff = list[tuple[str, JsonValue, JsonValue, str]]  # (field, before, after, presence)


@dataclass
class Comparison:
    """Two revisions and each record's material changes between them, each found at most once.

    Every answered question compares its own scope; records shared by many scopes are
    diffed (and their prose laid out) once per pair of revisions, not once per question.
    """

    before: Indexed
    after: Indexed
    diffs: dict[str, Diff] = field(default_factory=dict)

    def diff(self, record_id: str) -> Diff:
        if record_id not in self.diffs:
            self.diffs[record_id] = self._diff(record_id)
        return self.diffs[record_id]

    def _diff(self, record_id: str) -> Diff:
        a, b = self.before.records.get(record_id), self.after.records.get(record_id)
        if a is None or b is None:
            if a is None and b is None:
                return []
            was, now = (kind_of(r) if r is not None else None for r in (a, b))
            return [("(record)", was, now, "")]
        fa, fb = fields(a, self.before.parents), fields(b, self.after.parents)
        return [
            (name, fa.get(name), fb.get(name), how)
            for name, how in differing(a, b, fa, fb, laid=True)
        ]

    def changes(self, question: str) -> list[Change]:
        """Material changes over the question and what it cites in either revision."""
        listed, _ = self.capped(question, None)
        return listed

    def capped(self, question: str, limit: int | None) -> tuple[list[Change], int]:
        """The first ``limit`` changes (all, for ``None``), built, and how many more there are.

        Only the listed changes are built; the rest are counted from the cached diffs.
        """
        before, after = self.before, self.after
        scope = dict.fromkeys(
            [
                *cited(before.content, question, before.records),
                *cited(after.content, question, after.records),
            ]
        )
        found = ((record_id, d) for record_id in scope for d in self.diff(record_id))
        listed = [
            Change(
                record=record_id,
                field=name,
                before=x,
                after=y,
                reason=_reason(question, record_id, name, x, y, how),
            )
            for record_id, (name, x, y, how) in islice(found, limit)
        ]
        return listed, sum(1 for _ in found)


def _reason(
    question: str, record_id: str, field: str, before: JsonValue, after: JsonValue, how: str = ""
) -> str:
    if field == "parent":
        return f"{record_id} moved from parent {before or 'none'} to {after or 'none'}."
    if field == "(record)":
        return (
            f"{record_id} was {'removed' if after is None else 'added'}; it is cited by {question}."
        )
    if record_id == question:
        return f"The question's {field}{how} changed, so the earlier answer may no longer fit."
    return f"{record_id}, which {question} relies on, changed its {field}{how}."


def compare(question: str, before: Content, after: Content) -> list[Change]:
    """Material changes between two revisions, over the question and what it cites in either."""
    return Comparison(indexed(before), indexed(after)).changes(question)


def _impact(
    question: str, answer: Response | None, against: Callable[[int], Comparison | None]
) -> Impact:
    if answer is None:
        return Impact(item_id=question, status="unanswered")
    base = Impact(
        item_id=question, status="current", choice=answer.choice, baseline=answer.revision
    )
    comparison = against(answer.revision)
    if comparison is None:
        return base.model_copy(update={"status": "unresolved_baseline"})
    changes, omitted = comparison.capped(question, MAX_IMPACT_CHANGES)
    return base.model_copy(
        update={
            "status": "needs_review" if changes else "current",  # any change at all
            "changes": changes,
            "changes_omitted": omitted,
        }
    )


def _resolve(session: Session, revision: int | None) -> tuple[int, Content]:
    number = revision if revision is not None else latest_revision(session)
    content = revision_content(session, number)
    if content is None:
        msg = f"Unknown revision {number}: publish the session first, or pick a published revision."
        raise UnknownError(msg)
    return number, content


def document_changes(session: Session, number: int, content: Content) -> list[Change]:
    """What changed across the whole document since the previous revision (separate from impact)."""
    previous = revision_content(session, number - 1)
    if previous is None:
        return []
    old, new = records(previous), records(content)
    old_parents, new_parents = parents(previous), parents(content)
    changes: list[Change] = []
    if not same_json(previous.title, content.title):
        changes.append(
            Change(
                record="(document)",
                field="title",
                before=previous.title,
                after=content.title,
                reason="The title changed.",
            )
        )
    for record_id in sorted(old.keys() | new.keys()):
        a, b = old.get(record_id), new.get(record_id)
        if a is None or b is None:
            changes.append(
                Change(
                    record=record_id,
                    field="(record)",
                    before=kind_of(a) if a is not None else None,
                    after=kind_of(b) if b is not None else None,
                    reason=f"{record_id} was {'added' if a is None else 'removed'}.",
                )
            )
            continue
        fa, fb = fields(a, old_parents), fields(b, new_parents)
        changes.extend(
            Change(
                record=record_id,
                field=n,
                before=fa.get(n),
                after=fb.get(n),
                reason=f"{record_id} changed its {n}{how}.",
            )
            for n, how in differing(a, b, fa, fb, laid=False)
        )
    return changes


def impacts(session: Session, revision: int | None = None, status: Status | None = None) -> Impacts:
    """Each decision's status at ``revision`` (default: the latest), optionally filtered."""
    number, content = _resolve(session, revision)
    answers = latest_answers(session, number)
    questions = [card.id for card in content.cards if card.kind == "question"]
    questions += [item.id for item in content.items if item.id in answers]
    now = indexed(content)  # once per call, shared by every question and baseline
    pairs: dict[int, Comparison | None] = {}

    def against(baseline: int) -> Comparison | None:
        if baseline not in pairs:
            old = revision_content(session, baseline)
            pairs[baseline] = None if old is None else Comparison(indexed(old), now)
        return pairs[baseline]

    items = [_impact(q, answers.pop(q, None), against) for q in questions]
    items.extend(
        Impact(item_id=key, status="retired", choice=answer.choice, baseline=answer.revision)
        for key, answer in sorted(answers.items())
    )
    chosen = [i for i in items if status is None or i.status == status]
    counts: dict[str, int] = {name: sum(1 for i in items if i.status == name) for name in STATUSES}
    return Impacts(
        revision=number,
        items=chosen,
        counts=counts,
        document_changes=document_changes(session, number, content),
    )


def _unfollowable(item: Item, archived: set[str]) -> Iterable[str]:
    """Why each of an item's links cannot be followed."""
    for edge in ITEM_EDGES:
        yield from (
            f"{item.id} {edge} links archived {key}; unlink or restore it."
            for key in getattr(item, edge)
            if key in archived
        )
    yield from (
        f"{item.id} links {key}, which is not a followable https:// URL with a host."
        for key in item.external
        if not followable_url(key)
    )


def link_blockers(content: Content) -> Iterable[Blocker]:
    """Links a reader cannot follow: missing or archived targets, outside links with no URL."""
    archived = {item.id for item in content.items if item.archived}
    for item in content.items:
        if not item.archived:
            for reason in _unfollowable(item, archived):
                yield Blocker(item_id=item.id, kind="link", reason=reason)
    known = record_ids(content)
    for record in records(content).values():
        if isinstance(record, Card):
            for target in edges(record):
                if target in archived:
                    yield Blocker(
                        item_id=record.id,
                        kind="link",
                        reason=f"{record.id} links archived {target}; unlink or restore it.",
                    )
        for target in edges(record):
            if target not in known:
                yield Blocker(
                    item_id=record.id,
                    kind="link",
                    reason=f"{record.id} links {target}, which is not in this revision.",
                )


def _quality(content: Content, quality: Data) -> Iterable[Blocker]:
    rows = quality.get("items")
    if not isinstance(rows, dict):
        return
    archived = {item.id for item in content.items if item.archived}
    for item_id, row in sorted(rows.items()):
        if item_id in archived or not isinstance(row, dict) or row.get("score") == FULL_SCORE:
            continue
        missing = row.get("missing")
        names = ", ".join(str(m) for m in missing) if isinstance(missing, list) else "criteria"
        yield Blocker(
            item_id=item_id,
            kind="quality",
            reason=f"{item_id} is missing quality evidence: {names}.",
        )


OPEN_CHOICES = {
    "change": "has a requested change that this revision does not resolve; revise or accept it",
    "discuss": "is marked discuss",
    "defer": "is marked defer",
}


def blockers(
    session: Session,
    number: int,
    content: Content,
    quality: Data | None = None,
    found_impacts: Impacts | None = None,
) -> list[Blocker]:
    """Everything that prevents signing ``number``, before exceptions.

    ``quality`` and ``found_impacts``: ``report(content)`` and ``impacts(session, number)``
    when the caller already has them (each is costly on a large backlog).
    """
    found: list[Blocker] = []
    for impact in (found_impacts or impacts(session, number)).items:
        if impact.status == "retired":
            continue
        if impact.status != "current":
            reason = {
                "unanswered": "has no decision on this revision",
                "needs_review": "changed since it was answered; reconfirm it",
                "unresolved_baseline": "was answered on a revision that is not available",
            }[impact.status]
            found.append(
                Blocker(
                    item_id=impact.item_id, kind="decision", reason=f"{impact.item_id} {reason}."
                )
            )
        elif impact.choice in OPEN_CHOICES:
            kind: Literal["open", "deferred"] = "deferred" if impact.choice == "defer" else "open"
            found.append(
                Blocker(
                    item_id=impact.item_id,
                    kind=kind,
                    reason=f"{impact.item_id} {OPEN_CHOICES[impact.choice]}.",
                )
            )
    found.extend(link_blockers(content))
    found.extend(_quality(content, report(content) if quality is None else quality))
    return found


def signatures(session: Session, number: int | None = None) -> list[Signature]:
    return [s for s in load(session).signatures if number is None or s.revision == number]


def readiness(
    session: Session,
    revision: int | None = None,
    exceptions: Iterable[ExceptionRecord] = (),
    *,
    recorded: bool = True,
    quality: Data | None = None,
    found_impacts: Impacts | None = None,
) -> Readiness:
    """What still blocks sign-off of ``revision`` once ``exceptions`` are applied.

    ``recorded``: also apply the exceptions earlier signers approved, as read views do. The
    signing gate passes False, so each signer approves every exception they rely on.
    """
    number, content = _resolve(session, revision)
    found_impacts = found_impacts or impacts(session, number)
    found = blockers(session, number, content, quality, found_impacts)
    approved = [e for s in signatures(session, number) for e in s.exceptions]
    recorded_ = approved if recorded else []
    excepted = {e.item_id for e in (*exceptions, *recorded_)}
    remaining = [b for b in found if b.item_id not in excepted]
    counts = ReadinessCounts(
        open=sum(1 for b in remaining if b.kind in {"open", "decision", "link", "quality"}),
        deferred=sum(1 for b in remaining if b.kind == "deferred"),
        changed=sum(1 for i in found_impacts.items if i.status == "needs_review"),
        excepted=len({b.item_id for b in found} & excepted),
    )
    return Readiness(
        revision=number,
        ready=not remaining,
        blockers=remaining,
        counts=counts,
        signed=bool(signatures(session, number)),
        exceptions=approved,
    )


def manifest(
    session: Session,
    number: int,
    content: Content,
    exceptions: list[ApprovedException],
    found: Impacts | None = None,
) -> Data:
    """The immutable scope of a sign-off: deterministic for the same revision and decisions.

    ``found``: ``impacts(session, number)``, if the caller has it already.
    """
    rows: list[JsonValue] = []
    for record_id, record in sorted(records(content).items()):
        whole = record.model_dump(mode="json")  # every field: timestamps and discussion too
        rows.append(
            {"id": record_id, "type": kind_of(record), "digest": sha256(whole), "record": whole}
        )
    order: dict[str, JsonValue] = {
        "cards": [c.id for c in content.cards],
        "references": [r.id for r in content.references],
        "items": [i.id for i in content.items],
    }
    links: list[JsonValue] = sorted(
        (
            {"from": record.id, "edge": name, "to": target}
            for record in records(content).values()
            for name in (
                CARD_EDGES
                if isinstance(record, Card)
                else ITEM_EDGES
                if isinstance(record, Item)
                else ()
            )
            for target in getattr(record, name)
        ),
        key=canonical,
    )
    decisions: list[JsonValue] = [
        {"item_id": i.item_id, "status": i.status, "choice": i.choice, "baseline": i.baseline}
        for i in sorted((found or impacts(session, number)).items, key=lambda i: i.item_id)
    ]
    excepted: list[JsonValue] = [
        e.model_dump(mode="json", exclude={"approved_by"})
        for e in sorted(exceptions, key=lambda e: e.item_id)
    ]
    return {
        "format": MANIFEST_FORMAT,
        "session": session.id,
        "revision": number,
        "title": content.title,
        "content_digest": sha256(content.model_dump(mode="json")),
        "order": order,
        "records": rows,
        "relationships": links,
        "decisions": decisions,
        "exceptions": excepted,
    }


# A refusal names the first few blockers, then points at readiness's blockers and exceptions.
REPORTED_BLOCKERS = 5


def sign(session: Session, actor: Actor, request: SignInput, at: datetime) -> None:
    """Record a human reviewer's sign-off of the latest revision (``Service.write``'s apply)."""
    if actor.kind != "human":
        msg = "Only a human reviewer can sign; an agent cannot, whatever its role."
        raise AgentCannotSignError(msg)
    if session.members.get(actor.id) not in SIGNERS:
        msg = "Only a human reviewer can sign; the owner can grant the reviewer role."
        raise DeniedError(msg)
    latest = latest_revision(session)
    if session.state != "published" or request.revision != latest:
        msg = f"Only the latest published revision ({latest}) can be signed; refresh and review it."
        raise RevisionClosedError(msg)
    if any(s.actor == actor for s in signatures(session, latest)):
        msg = f"You already signed revision {latest}. A change needs a new revision to sign."
        raise AlreadySignedError(msg)
    for exception in request.exceptions:
        if exception.owner not in session.members:
            msg = f"Exception owner {exception.owner} is not a member of this session."
            raise InvalidError(msg)
    content = session.revisions[-1].content
    # Once each per sign-off: signing adds a signature, which changes no decision's impact.
    quality, decided = report(content), impacts(session, latest)
    found = {b.item_id for b in blockers(session, latest, content, quality, decided)}
    named = [e.item_id for e in request.exceptions]
    if len(set(named)) != len(named) or not set(named) <= found:
        msg = "Name each exception once, and only for an item that blocks sign-off."
        raise InvalidError(msg)
    state = readiness(
        session, latest, request.exceptions, recorded=False, quality=quality, found_impacts=decided
    )
    if not state.ready:
        listed = " ".join(b.reason for b in state.blockers[:REPORTED_BLOCKERS])
        more = len(state.blockers) - REPORTED_BLOCKERS
        listed += (
            f" And {more} more: readiness lists its blockers and, under exceptions, what earlier"
            " signers excepted, which you must except again or resolve."
            if more > 0
            else ""
        )
        msg = f"Not ready to sign: {listed} Resolve each, or record an owned exception for it."
        raise InvalidError(msg)
    approved = [ApprovedException(**e.model_dump(), approved_by=actor) for e in request.exceptions]
    scope = manifest(session, latest, content, approved, decided)
    feedback = load(session)
    feedback.signatures.append(
        Signature(
            revision=latest,
            actor=actor,
            at=at,
            digest=sha256(scope),
            manifest=scope,
            exceptions=approved,
        )
    )
    store(session, feedback)
    frozen = _live_record(session, latest, content, decided)  # now signed: readiness says so
    feedback = load(session)
    feedback.signatures[-1] = feedback.signatures[-1].model_copy(update={"frozen": frozen})
    store(session, feedback)


def threads(session: Session, number: int) -> list[JsonValue]:
    """Item discussion posted while revision ``number`` was published, never the draft's.

    An entry carries the revision live when it was posted (``Entry.revision``). The thread of
    ``number`` is every entry stamped with it, found in the live content and in every later
    revision's content, so it survives archiving, reopening, later drafts and later revisions,
    even when the item has since been removed. An entry posted before publication is part of
    the revision's own content, and one posted on a draft carries no stamp.

    Entries written before the stamp existed carry none either: for them, the earlier rule
    holds. While the session is still published at ``number``, what the live content holds
    beyond the revision's own is what was posted on it; after that, such an entry cannot be
    told from draft talk, so it is left out (a signed revision keeps what was frozen).
    """
    own = revision_content(session, number)
    if own is None:
        return []
    later = [r.content for r in reversed(session.revisions) if r.number > number]
    counts: dict[tuple[str, str], int] = {}  # each entry once, however many copies hold it
    entries: dict[tuple[str, str], JsonValue] = {}
    for content in (session.content, *later):
        seen: Counter[tuple[str, str]] = Counter()
        for item in content.items:
            for entry in item.discussion:
                if entry.revision == number and not entry.imported:
                    key = (item.id, entry.model_dump_json())
                    seen[key] += 1
                    entries.setdefault(key, {"item_id": item.id, **entry.model_dump(mode="json")})
        for key, count in seen.items():
            counts[key] = max(counts.get(key, 0), count)
    found = [entries[key] for key, count in counts.items() for _ in range(count)]
    if session.state == "published" and number == len(session.revisions):
        found += _unstamped_since(own, session.content)
    return found


def _unstamped_since(own: Content, live: Content) -> list[JsonValue]:
    """Unstamped entries the live content holds beyond the revision's own (pre-stamp data)."""
    before = {item.id: item.discussion for item in own.items}
    found: list[JsonValue] = []
    for item in live.items:
        if item.id not in before:
            continue  # not in the published revision
        seen = Counter(entry.model_dump_json() for entry in before[item.id])
        for entry in item.discussion:
            key = entry.model_dump_json()
            if seen[key]:
                seen[key] -= 1
            elif entry.revision is None and not entry.imported:
                found.append({"item_id": item.id, **entry.model_dump(mode="json")})
    return found


def _live_record(
    session: Session, number: int, content: Content, found: Impacts | None = None
) -> Data:
    """What a handover reports about ``number`` from the current feedback.

    ``found``: ``impacts(session, number)``, if the caller has it already.
    """
    discussion = [e for e in load(session).events if e.revision == number and not e.imported]
    quality, found = report(content), found or impacts(session, number)  # once each
    ready = readiness(session, number, quality=quality, found_impacts=found)
    return {
        "decisions": found.model_dump(mode="json"),
        "readiness": ready.model_dump(mode="json"),
        "discussion": json_events(discussion),
        "threads": threads(session, number),
        "report": quality,
    }


class SignatureView(Model):
    """A sign-off as readers see it (the manifest is in the handover export)."""

    revision: int
    actor: Actor
    at: datetime
    digest: str


def signature_view(signature: Signature) -> SignatureView:
    return SignatureView(
        revision=signature.revision, actor=signature.actor, at=signature.at, digest=signature.digest
    )


class SignedCopy(Model):
    """One sign-off as exported: its own manifest, so each signer's digest can be checked."""

    revision: int
    actor: Actor
    at: datetime
    digest: str
    manifest: Data
    exceptions: list[ApprovedException]


def handover(session: Session, revision: int | None = None) -> Data:
    """The read-only handover of one published revision, as JSON-ready data.

    Only published revision content, shared discussion on that revision and signatures of it:
    never the working draft, never private notes or anything about them. A signed revision
    exports the record as its latest signer approved it, never feedback written since.
    """
    number, content = _resolve(session, revision)
    signed = signatures(session, number)
    omitted: list[JsonValue] = []
    scope: Data | None
    if signed and signed[-1].frozen:
        record_ = signed[-1].frozen
        scope = signed[-1].manifest
        # The digest as signed, under the rules its manifest's format names: never recomputed,
        # so a signature still verifies after the canonical rules change.
        scope_digest: str | None = signed[-1].digest
    else:
        decided = impacts(session, number)  # once for the record and the manifest
        record_ = _live_record(session, number, content, decided)
        try:
            scope = manifest(session, number, content, [], decided)
            scope_digest = sha256(scope)
        except InvalidError as error:  # content no client could verify: export it, unsigned
            scope, scope_digest = None, None
            omitted.append(f"No manifest: this revision cannot be signed. {error}")
    copies: list[JsonValue] = [
        SignedCopy(
            revision=s.revision,
            actor=s.actor,
            at=s.at,
            digest=s.digest,
            manifest=s.manifest,
            exceptions=s.exceptions,
        ).model_dump(mode="json")
        for s in signed
    ]
    return {
        "format": HANDOVER_FORMAT,
        "read_only": True,
        "session": {"id": session.id, "title": content.title},
        "revision": number,
        "content": content.model_dump(mode="json"),
        "decisions": record_["decisions"],
        "readiness": record_["readiness"],
        "signatures": copies,
        "exceptions": [e.model_dump(mode="json") for s in signed for e in s.exceptions],
        "manifest": scope,
        "manifest_digest": scope_digest,
        "discussion": record_["discussion"],
        "threads": record_.get("threads", []),
        "report": record_["report"],
        "omissions": [
            "Private notes and everything about them are excluded.",
            "Unpublished draft changes are excluded.",
            (
                "Feedback and discussion written after the latest sign-off are excluded; they are "
                "in the live session."
            ),
            "Signing records approval only; it grants no permission to publish anywhere.",
            *omitted,
        ],
    }


def _text(value: JsonValue) -> str:
    return html.escape(value if isinstance(value, str) else shown(value), quote=True)


CSP = "default-src 'none'; style-src 'unsafe-inline'"
STYLE = (
    "body{font-family:sans-serif;max-width:60rem;margin:auto}"
    "td,th{border:1px solid #999;padding:.2rem}pre{white-space:pre-wrap}"
)


def _table(head: tuple[str, ...], rows: Iterable[tuple[JsonValue, ...]]) -> str:
    header = "".join(f"<th>{_text(h)}</th>" for h in head)
    return f"<table><tr>{header}</tr>{_rows(rows)}</table>"


def _rows(rows: Iterable[tuple[JsonValue, ...]]) -> str:
    return "".join(
        "<tr>" + "".join(f"<td>{_text(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )


def render_html(snapshot: Data) -> str:
    """Self-contained, inert HTML of a handover: escaped text, no scripts, forms, links or loads."""
    session = snapshot["session"]
    title = session.get("title") if isinstance(session, dict) else ""
    decisions = snapshot["decisions"]
    listed = decisions.get("items") if isinstance(decisions, dict) else None
    items = listed if isinstance(listed, list) else []
    sigs = snapshot["signatures"] if isinstance(snapshot["signatures"], list) else []
    discussion = snapshot["discussion"] if isinstance(snapshot["discussion"], list) else []
    thread = snapshot.get("threads")
    posted = thread if isinstance(thread, list) else []
    omissions = snapshot["omissions"] if isinstance(snapshot["omissions"], list) else []

    def cells(row: JsonValue, keys: tuple[str, ...]) -> tuple[JsonValue, ...]:
        return tuple(row.get(k) for k in keys) if isinstance(row, dict) else ()

    body = "".join(
        [
            f"<h1>{_text(title)} — revision {_text(snapshot['revision'])}</h1>",
            (
                "<p><strong>Read-only offline copy.</strong> Nothing here is interactive or live; "
                "links are shown as text.</p>"
            ),
            "<h2>Sign-off</h2>",
            (
                _table(
                    ("Reviewer", "At", "Digest"),
                    (cells(s, ("actor", "at", "digest")) for s in sigs),
                )
                if sigs
                else "<p>Not signed.</p>"
            ),
            f"<p>Manifest digest: {_text(snapshot['manifest_digest'])}</p>",
            "<h2>Decisions</h2>",
            _table(
                ("Item", "Status", "Choice", "Baseline"),
                (cells(i, ("item_id", "status", "choice", "baseline")) for i in items),
            ),
            "<h2>Discussion</h2>",
            _table(
                ("Item", "Actor", "Comment"),
                (cells(e, ("item_id", "actor", "comment")) for e in discussion),
            ),
            "<h2>Item discussion after publication</h2>",
            (
                _table(
                    ("Item", "Actor", "At", "Text"),
                    (cells(e, ("item_id", "actor", "at", "text")) for e in posted),
                )
                if posted
                else "<p>None.</p>"
            ),
            "<h2>Omissions</h2><ul>" + "".join(f"<li>{_text(o)}</li>" for o in omissions) + "</ul>",
            "<h2>Machine-readable record</h2><pre>"
            + html.escape(
                json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2), quote=True
            )
            + "</pre>",
        ]
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>{_text(title)} (read-only)</title>"
        f"<style>{STYLE}</style></head><body>"
        f"{body}</body></html>"
    )


def history_page(session: Session, cursor: int = 0, limit: int = 50) -> HistoryPage:
    """History from offset ``cursor``: every member's is the same (a note write has no event)."""
    if not 1 <= limit <= MAX_PAGE or cursor < 0:
        msg = f"limit must be 1..{MAX_PAGE} and cursor at least 0."
        raise InvalidError(msg)
    seen = session.history
    end = cursor + limit
    return HistoryPage(events=seen[cursor:end], next_cursor=end if end < len(seen) else None)


_QUALITY: TypeAdapter[QualityReport] = TypeAdapter(QualityReport)


class FeedbackView(Model):
    events: list[Response]
    impacts: list[Impact]
    signatures: list[SignatureView]
    blockers: list[str]


class SessionView(Model):
    """The full session view, as REST and MCP return it, for one reader."""

    id: str
    version: int
    title: str
    state: str
    members: dict[str, str]
    role: Role
    actor: Actor
    content: Content
    revision: int
    feedback: FeedbackView
    report: QualityReport


def session_view(session: Session, actor: Actor) -> SessionView:
    """The session as ``actor`` may read it: shared feedback plus only their own private notes."""
    published = bool(session.revisions)
    live = report(session.content)  # once per view; readiness shares it while nothing changed
    shared = live if published and session.content == session.revisions[-1].content else None
    found = impacts(session) if published else None
    ready = readiness(session, quality=shared, found_impacts=found) if published else None
    return SessionView(
        id=session.id,
        version=session.version,
        title=session.title,
        state=session.state,
        members=dict(session.members),
        role=session.members[actor.id],  # every reader is a member; nobody leaves themselves
        actor=actor,
        content=session.content,
        revision=latest_revision(session),
        feedback=FeedbackView(
            events=visible(session, actor),
            impacts=found.items if found else [],
            signatures=[signature_view(s) for s in signatures(session)],
            blockers=[b.reason for b in ready.blockers] if ready else [],
        ),
        report=_QUALITY.validate_python(live),
    )
