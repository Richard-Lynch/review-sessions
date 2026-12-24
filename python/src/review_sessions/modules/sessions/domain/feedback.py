"""Feedback inputs and stored shapes: what a caller sends and what a session's feedback holds.

Framework-free pydantic models only; the rules that use them are in ``application/``.
"""

import re
from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, ConfigDict, Field, model_validator

from review_sessions.modules.sessions.domain.errors import DeniedError
from review_sessions.modules.sessions.domain.models import (
    MAX_COUNT,
    Actor,
    ConflictError,
    Data,
    Identifier,
    Model,
    Session,
    unique_id,
)


class AgentCannotSignError(DeniedError):
    """Sign-off is a human reviewer's: no role lets an agent sign."""


class AgentCannotDecideError(DeniedError):
    """A decision is a human owner's or reviewer's: an agent comments instead."""


class RevisionClosedError(ConflictError):
    """The request names a revision that is not the latest published one."""


class AlreadySignedError(ConflictError):
    """The actor's signature on this revision already stands."""


class DecisionFinalError(ConflictError):
    """The revision is signed, so its decisions cannot change."""


class AnchorMovedError(ConflictError):
    """The anchor's quote is not at its range in the latest revision."""


type Choice = Literal["accept", "change", "discuss", "defer"]
type Action = Literal["add", "edit", "archive", "share"]
type Scope = Literal["shared", "private"]

MAX_COMMENT = 50_000
MAX_PAGE = 200
WRITERS = frozenset({"owner", "editor", "reviewer"})
DECIDERS = frozenset({"owner", "reviewer"})
SIGNERS = frozenset({"reviewer"})  # issue 4 AC4: only an authorised human reviewer signs


def _not_blank(text: str) -> str:
    if not text.strip():
        msg = "must say something: text of only spaces or line breaks is empty"
        raise ValueError(msg)
    return text


# Required free text: kept exactly as written, but never empty or only whitespace.
type NonBlank = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]


RETRY_KEY = (
    "Reuse it to retry the same write, resending the input exactly as the attempt that committed"
    " sent it: its `version` included (after a version conflict, the version it was re-applied"
    " at), and the same key order inside free-form values (an item's `custom`, a project's"
    " `fields`, a form's definitions and answers, and in a package each history event's"
    " `changed` and `session_changed`)."
)


class Write(Model):
    """Every write names the version it was read at and a retry key."""

    version: int = Field(ge=1, le=MAX_COUNT)
    retry_key: str = Field(min_length=1, max_length=128, description=RETRY_KEY)


class Anchor(Model):
    """A quoted range of one text field: code points, end-exclusive."""

    field: Literal["title", "body", "recommendation", "excerpt", "scope"] = "body"
    start: int = Field(ge=0, le=MAX_COUNT)
    end: int = Field(ge=1, le=MAX_COUNT)
    quote: str = Field(min_length=1, max_length=10_000)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start or self.end - self.start != len(self.quote):
            msg = "An anchor's end must follow its start and span exactly its quote."
            raise ValueError(msg)
        return self


class FeedbackInput(Write):
    """One feedback write: an answer, a comment, both together, or a change to your comment."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version": 8,
                    "retry_key": "cleo-e1-r1",
                    "revision": 1,
                    "item_id": "E1",
                    "choice": "change",
                    "comment": "Keep each stop under two minutes, not three.",
                    "anchor": {"field": "scope", "start": 0, "end": 9, "quote": "Six stops"},
                }
            ]
        }
    )

    item_id: Identifier
    revision: int = Field(ge=1, le=MAX_COUNT)
    action: Action = "add"
    choice: Choice | None = None
    comment: NonBlank | None = Field(default=None, max_length=MAX_COMMENT)
    private: bool = False
    anchor: Anchor | None = None
    comment_id: Identifier | None = None
    notes_seq: int | None = Field(
        default=None,
        ge=0,
        le=MAX_COUNT,
        description=(
            "How many events your private-note stream had when you read it (0 for none): "
            "required to edit, archive or share a private note (so a share publishes only "
            "the text you saw), optional to add one, and checked instead of `version` by a "
            "write that changes only your notes."
        ),
    )

    def payload(self) -> Data:
        """What the retry receipt fingerprints: everything but the version, key and notes_seq."""
        return self.model_dump(mode="json", exclude={"version", "retry_key", "notes_seq"})


class Response(Model):
    """One feedback event, as stored and as read."""

    id: Identifier = Field(default_factory=unique_id)
    seq: int = Field(ge=1)
    at: datetime
    actor: Actor
    item_id: Identifier
    revision: int
    action: Action = "add"
    choice: Choice | None = None
    comment: str | None = None
    comment_id: Identifier | None = None
    anchor: Anchor | None = None
    anchor_status: Literal["exact", "stale"] | None = None
    private: bool = False
    imported: bool = False


def _iso_day(value: object) -> object:
    """Only ``YYYY-MM-DD`` text (or a date): no timestamps or other forms pydantic would take."""
    if isinstance(value, date) or (isinstance(value, str) and ISO_DAY.fullmatch(value)):
        return value
    msg = "a date is a calendar day written YYYY-MM-DD"
    raise ValueError(msg)


ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# A real calendar day (2026-13-45 is refused), written YYYY-MM-DD in and out.
type Day = Annotated[date, BeforeValidator(_iso_day), Field(examples=["2026-04-30"])]


class OwnedException(Model):
    """An explicit, owned exception to one sign-off blocker, as stored (read as it was kept)."""

    item_id: Identifier
    owner: Identifier = Field(description="The session member who owns the open work.")
    reason: str = Field(min_length=1, max_length=5_000)
    date: Day
    scope: str = Field(min_length=1, max_length=500)


class ExceptionRecord(OwnedException):
    """An exception a reviewer asks for at sign-off: its reason and scope must say something."""

    reason: NonBlank = Field(max_length=5_000)
    scope: NonBlank = Field(max_length=500)


class ApprovedException(OwnedException):
    """An exception as signed: who approved it."""

    approved_by: Actor


class Signature(Model):
    """A sign-off bound to one revision's manifest digest."""

    revision: int
    actor: Actor
    at: datetime
    digest: str
    manifest: Data
    exceptions: list[ApprovedException] = Field(default_factory=list)
    frozen: Data = Field(
        default_factory=dict,
        description="The handover as signed: decisions, readiness, discussion and report.",
    )


class Feedback(Model):
    """One session's feedback as one actor reads it.

    ``events`` and ``signatures`` are stored in the session's snapshot. ``private`` is only the
    calling actor's own note stream, stored apart from every snapshot and added per read; it is
    empty in anything stored, packaged or exported.
    """

    events: list[Response] = Field(default_factory=list)
    private: dict[str, list[Response]] = Field(default_factory=dict)
    signatures: list[Signature] = Field(default_factory=list)


class FeedbackPage(Model):
    """One page of a stream: events after the cursor, and where to resume."""

    events: list[Response]
    next_cursor: int | None


def load(session: Session) -> Feedback:
    return Feedback.model_validate(session.feedback)


def store(session: Session, feedback: Feedback) -> None:
    session.feedback = feedback.model_dump(mode="json")


class PackagedFeedback(Model):
    """What a workspace package carries: the shared stream only.

    No private notes or anything about them, and no sign-offs: a signed handover is its own
    export, never part of the draft workspace package.
    """

    events: list[Response] = Field(default_factory=list)


class SignInput(Write):
    """Sign one revision, naming an owned exception for each blocker you accept."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version": 14,
                    "retry_key": "cleo-sign-r2",
                    "revision": 2,
                    "exceptions": [
                        {
                            "item_id": "I2",
                            "owner": "ada.owner",
                            "reason": "Captions wait for the accessibility review.",
                            "date": "2026-04-30",
                            "scope": "Captions only; the tour ships without them.",
                        }
                    ],
                }
            ]
        }
    )

    revision: int = Field(ge=1, le=MAX_COUNT)
    exceptions: list[ExceptionRecord] = Field(default_factory=list)

    def payload(self) -> Data:
        return self.model_dump(mode="json", exclude={"version", "retry_key"})
