"""Portable session values. No adapter-provided identity is accepted in a mutation body."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue

from review_sessions.modules.sessions.domain.errors import SessionError

# A path segment as is: no whitespace, control characters or URL delimiters, so REST can
# address every record.
IDENTIFIER = r"^[^\s\x00-\x1f\x7f/?#%\\]+$"
MAX_IDENTIFIER = 128
MAX_VERSION = 1_000_000
# Counts and estimates a caller supplies: exact in every JSON client (below 2**53), and far above
# any real backlog's files, tokens or minutes.
MAX_COUNT = 1_000_000_000_000
# "." and ".." are dot segments: URL handling resolves them, so no record could be addressed.
DOTS = frozenset({".", ".."})


def not_dots(value: str) -> str:
    if value in DOTS:
        msg = "An identifier cannot be . or .."
        raise ValueError(msg)
    return value


type Identifier = Annotated[
    str,
    Field(min_length=1, max_length=MAX_IDENTIFIER, pattern=IDENTIFIER),
    AfterValidator(not_dots),
]
type Role = Literal["owner", "editor", "reviewer", "reader"]
type State = Literal["draft", "published", "archived"]
type Data = dict[str, JsonValue]
type Text = Annotated[str, Field(max_length=200_000)]
type Short = Annotated[str, Field(max_length=500)]
type Version = Annotated[int, Field(ge=1, le=MAX_VERSION)]

MAX_RECOVERIES = 50
MAX_NOTES = 1_000  # private-note events per author per session


class ConflictError(SessionError):
    """A stale version, a retry key reused with different input, or an import collision."""


class StaleVersionError(ConflictError):
    """Another writer committed first; the losing change is kept for its author to recover."""


class RetryKeyReusedError(ConflictError):
    """The retry key already committed different input: re-read before any new write.

    The first write may be this one resent in another serialisation, so a new key is only for
    a change meant as a different write
    (https://github.com/Richard-Lynch/review-sessions/issues/37).
    """


class IdCollisionError(ConflictError):
    """An import named a session ID already in use."""


class CreateCollisionError(ConflictError):
    """A create's derived session ID is already taken: nothing was kept, so create anew."""


class NotesChangedError(ConflictError):
    """The author's own private notes changed since they were read (another tab, say)."""


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Actor(Model):
    """Who acts: resolved by an adapter from a trusted credential, never from a request body."""

    id: Identifier
    kind: Literal["human", "agent"]


class Card(Model):
    """One ordered block of a review: a question, a section or a checklist."""

    id: Identifier
    title: Short = Field(min_length=1)
    kind: Literal["question", "section", "checklist"] = "question"
    body: Text = ""
    recommendation: Text = ""
    alternatives: list[Text] = []
    evidence: list[Identifier] = []
    depends_on: list[Identifier] = []


class Reference(Model):
    """A cited document, recorded as given: the service never fetches ``locator``."""

    id: Identifier
    title: Short = Field(min_length=1)
    locator: Text = Field(min_length=1)
    version: Short = Field(min_length=1)
    excerpt: Text = ""


class Entry(Model):
    """One message of an item's revisioned discussion thread (not private feedback).

    ``revision``: the published revision live when it was posted, ``None`` when it was posted on a
    draft (or before entries carried a stamp), so a handover finds the thread posted on a revision
    wherever the item has since gone. Left out of the dump when ``None``: content written before
    the stamp existed serialises byte for byte as it did, so a digest over it (a signed manifest's
    ``content_digest``) is unchanged.
    """

    actor: Actor
    at: datetime
    text: Text = Field(min_length=1)
    imported: bool = False
    revision: Version | None = Field(default=None, exclude_if=lambda value: value is None)


class Attachment(Model):
    """A descriptor only: nothing is uploaded or hosted."""

    name: Short = Field(min_length=1)
    media_type: Short = Field(min_length=1)
    locator: Text = Field(min_length=1)
    digest: Short | None = None


class Project(Model):
    """Membership of a project board, with its typed fields (``status`` among them)."""

    name: Short = Field(min_length=1)
    fields: Data = {}


class Form(Model):
    """A structured issue template: its identity, field definitions and answers, verbatim."""

    id: Short = Field(min_length=1)
    version: Short = Field(min_length=1)
    definitions: Data = {}
    answers: Data = {}


def now() -> datetime:
    return datetime.now(UTC)


def unique_id() -> str:
    return str(uuid4())


class Item(Model):
    """A drafted epic, issue or task. ``id`` is local and immutable; ``key`` is an editable label.

    ``provided`` names the fields a caller supplied (on add or patch) and ``cleared`` those a patch
    explicitly cleared (sent as null). A field in neither is missing; a provided field holding its
    empty value is empty. Both lists are stored and travel in packages, so the distinction
    survives storage and round trips (``backlog.presence``).
    """

    id: Identifier = Field(default_factory=unique_id)
    key: Short = ""
    kind: Literal["epic", "issue", "task", "custom"] = "issue"
    custom_kind: Short = ""
    title: Short = ""
    body: Text = ""
    author: Short = ""
    owner: Short = ""
    assignees: list[Short] = []
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    repository: Short = ""
    state: Literal["open", "closed"] = "open"
    reason: Short = ""
    labels: list[Short] = []
    milestone: Short = ""
    projects: list[Project] = []
    status: Short = ""
    review_status: Short = ""
    children: list[Identifier] = []
    blockers: list[Identifier] = []
    related: list[Identifier] = []
    evidence: list[Identifier] = []
    external: list[Text] = []
    attachments: list[Attachment] = []
    form: Form | None = None
    custom: Data = {}
    cleared: list[Short] = []
    provided: list[Short] = []
    archived: bool = False
    discussion: list[Entry] = []
    scope: Text = ""
    acceptance: list[Text] = []
    proof: list[Text] = []
    changes: list[Text] = []
    file_count: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    files: list[Text] = []
    size: Short = ""
    tokens: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    minutes: int | None = Field(default=None, ge=0, le=MAX_COUNT)
    accounting: Literal["direct", "rollup", "excluded"] = "direct"
    exceptions: list[Text] = []


class Content(Model):
    """What a revision freezes. Every structured block is optional."""

    title: Short = Field(min_length=1)
    cards: list[Card] = []
    references: list[Reference] = []
    items: list[Item] = []


class Revision(Model):
    """A published, immutable copy of the content. ``imported``: inert provenance from a package."""

    number: Version
    content: Content
    at: datetime
    actor: Actor
    imported: bool = False


class Event(Model):
    """One committed change: who, when, what changed and the version it produced.

    ``imported`` marks an event copied from a package: provenance only, never this server's record.
    ``changed`` names each record and its changed fields; ``session_changed`` what changed on the
    session itself: ``members`` (``"<id>: <role>"``, or ``"<id>: removed"``), ``title`` (the new
    title) and ``order`` (the lists reordered: ``cards``, ``references``, ``items``). It is left
    out when empty, so an event without one dumps as it did before it existed.
    """

    actor: Actor
    at: datetime
    action: Short
    version: Version
    changed: dict[str, list[str]] = {}
    session_changed: dict[str, list[str]] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    imported: bool = False


class Session(Model):
    """A session at one version. Every version is stored whole and never rewritten."""

    id: Identifier
    version: Version = 1
    title: Short
    state: State = "draft"
    members: dict[str, Role]
    content: Content
    revisions: list[Revision] = []
    feedback: Data = {}
    history: list[Event] = []


class Summary(Model):
    """A list row: enough to choose a session without loading it."""

    id: Identifier
    title: str
    version: int
    state: State


class Page(Model):
    sessions: list[Summary]
    next_cursor: int | None


class Recovery(Model):
    """A change that lost a version race, kept for its author to re-apply after a refresh.

    ``retry`` is the author's scoped retry digest: a retried request is kept once.
    """

    id: Identifier = Field(default_factory=unique_id)
    retry: Annotated[str, Field(max_length=128)] = ""
    sid: Identifier
    actor: Actor
    at: datetime
    base_version: int
    operation: Short
    payload: Data


class Command(Model):
    action: Short = Field(min_length=1)
    data: Data = {}
