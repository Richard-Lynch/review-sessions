"""Review results: what a caller reads about a session's decisions, readiness and history.

Framework-free pydantic models and the canonical digest; the rules that compute them are in
``application/decisions.py``.
"""

import hashlib
import json
import math
from decimal import Decimal
from typing import Literal, TypedDict

from pydantic import Field, JsonValue, model_validator

from review_sessions.modules.sessions.domain.backlog import Filter
from review_sessions.modules.sessions.domain.errors import InvalidError
from review_sessions.modules.sessions.domain.feedback import ApprovedException
from review_sessions.modules.sessions.domain.models import (
    MAX_COUNT,
    Card,
    Event,
    Item,
    Model,
    Reference,
)

type Status = Literal["current", "needs_review", "unresolved_baseline", "retired", "unanswered"]
STATUSES: tuple[Status, ...] = (
    "current",
    "needs_review",
    "unresolved_baseline",
    "retired",
    "unanswered",
)
FULL_SCORE = 100
MAX_VALUE = 2_000  # characters of one before/after value; get_record serves the whole record
# Changes listed per impact, in cited order; the rest are counted in changes_omitted.
MAX_IMPACT_CHANGES = 50
MANIFEST_FORMAT = "review-manifest/2"  # the first published format; RFC 8785 (see canonical)
HANDOVER_FORMAT = "review-handover/1"
CARD_EDGES = ("evidence", "depends_on")
ITEM_EDGES = ("children", "blockers", "related", "evidence")
# Never compared: no handover or package a reviewer reads differs in what an answer decided.
# created_at and updated_at are when, not what; discussion is talk about the item, exported
# beside it (threads), and posting it never changes the content's substance.
VOLATILE = frozenset({"created_at", "updated_at", "discussion"})
# Per-field presence (missing, empty, set, cleared): compared under each field's own name,
# since the handover's content and every package carry it for an importer to read.
PRESENCE = frozenset({"provided", "cleared"})


class Change(Model):
    """One changed field of one record, before and after, with why it matters."""

    record: str
    field: str
    before: JsonValue = None
    after: JsonValue = None
    reason: str
    truncated: bool = Field(
        default=False, description="A value was cut to its first characters; read the record."
    )

    @model_validator(mode="before")
    @classmethod
    def _clip(cls, data: object) -> object:
        """Bound the size of each value, so many questions over one big record stay small."""
        if not isinstance(data, dict):
            return data
        clipped = dict(data)
        for side in ("before", "after"):
            value = clipped.get(side)
            text = value if isinstance(value, str) else shown(value)
            if len(text) > MAX_VALUE:
                clipped[side] = text[:MAX_VALUE] + "…"
                clipped["truncated"] = True
        return clipped


class Impact(Model):
    """Whether a question's recorded decision still fits a revision."""

    item_id: str
    status: Status
    choice: str | None = None
    baseline: int | None = None
    changes: list[Change] = Field(
        default_factory=list,
        description=(
            f"What changed, in cited order: at most {MAX_IMPACT_CHANGES}; read the records for"
            " the rest."
        ),
    )
    changes_omitted: int = Field(
        default=0,
        ge=0,
        description="How many further changes the list leaves out; the status counts them all.",
    )


class Impacts(Model):
    """Every decision's impact at one revision, with counts that match the filtered list."""

    revision: int
    items: list[Impact]
    counts: dict[str, int]
    document_changes: list[Change]


class Blocker(Model):
    item_id: str
    kind: Literal["decision", "open", "deferred", "link", "quality"]
    reason: str


# The quality report's shape (domain.backlog.report builds it): typed for OpenAPI and MCP
# discovery and checked on every view. TypedDicts, because a criterion's key is "pass".
Criterion = TypedDict("Criterion", {"id": str, "name": str, "pass": bool, "evidence": str})


class Totals(TypedDict):
    items: int
    minutes: int
    tokens: int


class ItemReport(TypedDict):
    score: int
    criteria: list[Criterion]
    missing: list[str]
    exceptions: list[str]
    preview: str
    parent: str | None
    totals: Totals
    blocks: list[str]
    linked_from: list[str]


class QualityReport(TypedDict):
    """Per-item score with its criteria, inverse edges and rolled-up direct estimates."""

    items: dict[str, ItemReport]
    totals: Totals
    milestones: dict[str, Totals]
    diagnostics: list[str]


class ReadinessCounts(Model):
    """How many blockers are open or deferred, answers need review, and items are excepted."""

    open: int
    deferred: int
    changed: int
    excepted: int


class Readiness(Model):
    revision: int
    ready: bool
    blockers: list[Blocker]
    counts: ReadinessCounts
    signed: bool
    exceptions: list[ApprovedException] = Field(
        default_factory=list,
        description=(
            "The exceptions this revision's signers approved, in signing order: what the "
            "excepted count covers, with each one's owner, reason, date and scope."
        ),
    )


MAX_SAFE_INTEGER = 2**53 - 1  # the largest integer every JSON client reads exactly
# ECMAScript's bounds for writing a number without an exponent (Number::toString).
PLAIN_DIGITS = 21
PLAIN_FRACTION = -6


def canonical(value: object) -> str:
    """Digest input: the JSON Canonicalization Scheme (RFC 8785), which any client reproduces.

    Test vectors for a second client: docs/examples/digest-vectors.json (input, canonical text
    and digest; a test holds them to this function).

    No whitespace; strings as UTF-8 with only the required escapes; object keys sorted by
    their UTF-16 code units (as JavaScript sorts, which differs from code point order for
    characters beyond U+FFFF); numbers written as ECMAScript writes them (``1.0`` is ``1``,
    ``1e21`` is ``1e+21``). Refused (InvalidError), because a client could not reproduce
    them: NaN and infinities, integers beyond ±(2^53 - 1), and non-string keys. The manifest
    names these rules by its format, MANIFEST_FORMAT.
    """
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            msg = f"Integer {value} is too large to sign: store it as a string."
            raise InvalidError(msg)
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list | tuple):
        return "[" + ",".join(canonical(entry) for entry in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            msg = "Only text keys can be signed."
            raise InvalidError(msg)
        keys = sorted(value, key=lambda key: str(key).encode("utf-16-be"))
        return "{" + ",".join(f"{canonical(k)}:{canonical(value[k])}" for k in keys) + "}"
    msg = f"A {type(value).__name__} cannot be signed."
    raise InvalidError(msg)


def _number(value: float) -> str:
    """A finite float as ECMAScript's Number::toString writes it (RFC 8785, section 3.2.2.3)."""
    if not math.isfinite(value):
        msg = "NaN and infinity cannot be signed."
        raise InvalidError(msg)
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    exact = Decimal(repr(abs(value)))  # repr: the shortest digits that round-trip, as ES uses
    whole = "".join(map(str, exact.as_tuple().digits))
    digits = whole.rstrip("0")
    exponent = int(exact.as_tuple().exponent) + len(whole) - len(digits)
    k, n = len(digits), len(digits) + exponent  # value = 0.<digits> x 10^n
    if k <= n <= PLAIN_DIGITS:
        return sign + digits + "0" * (n - k)
    if 0 < n <= PLAIN_DIGITS:
        return sign + digits[:n] + "." + digits[n:]
    if PLAIN_FRACTION < n <= 0:
        return sign + "0." + "0" * -n + digits
    mantissa = digits[0] + ("." + digits[1:] if k > 1 else "")
    return f"{sign}{mantissa}e{'+' if n > 1 else '-'}{abs(n - 1)}"


def same_json(a: object, b: object) -> bool:
    """Equal as JSON values of the same kind: ``true`` is not ``1``, ``"1"`` is not ``1``.

    Numbers compare by value (``1`` and ``1.0`` are one JSON number, as in a digest); arrays
    in order; objects by their keys and values, recursively.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        return len(a) == len(b) and all(same_json(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def shown(value: object) -> str:
    """A value as JSON for display (clipping, HTML): never refused, never a digest input."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256(value: object) -> str:
    return "sha256:" + hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


class HistoryPage(Model):
    """One page of the session's audit history, oldest first."""

    events: list[Event]
    next_cursor: int | None


class RecordView(Model):
    """One card, reference or item, without the rest of a large review."""

    revision: int | None = Field(description="The published revision, or null for the draft.")
    record: Card | Reference | Item


MAX_QUERY = 200  # characters of one search criterion


class ItemQuery(Filter):
    """Search one revision's items (or the draft's): every given criterion must match.

    ``text`` matches the key, title or body, ignoring case; ``archived`` false (the default)
    leaves archived items out and null includes them.
    """

    revision: int | None = Field(
        default=None, ge=1, le=MAX_COUNT, description="Null searches the draft."
    )
    kind: str | None = Field(default=None, max_length=MAX_QUERY)
    label: str | None = Field(default=None, max_length=MAX_QUERY)
    milestone: str | None = Field(default=None, max_length=MAX_QUERY)
    status: str | None = Field(default=None, max_length=MAX_QUERY)
    text: str | None = Field(default=None, max_length=MAX_QUERY)


class ItemPage(Model):
    """One page of matching items in record order; ``next_cursor`` is null at the end."""

    revision: int | None
    items: list[Item]
    total: int = Field(ge=0, description="How many items match, across every page.")
    next_cursor: int | None
