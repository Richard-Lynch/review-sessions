"""The sessions use cases every interface (REST, MCP, web) calls.

The ``actor`` is always the one an adapter resolved from a trusted credential. Errors, from
``domain.errors`` and ``domain.models``: ``DeniedError`` (denied, also what a non-member gets for
a session that exists, as ``domain.errors`` explains), ``UnknownError`` (no such session, or a
record inside one the actor may not see, such as another member's note), ``InvalidError`` (invalid
input) and ``ConflictError`` (stale version,
reused retry key, collision; ``StaleVersionError`` when the change was kept for recovery,
``NotesChangedError`` when the author's own notes moved). Any other exception is a fault.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from pydantic import Field

from review_sessions.modules.sessions.domain.decisions import (
    HistoryPage,
    Impacts,
    ItemPage,
    ItemQuery,
    Readiness,
    RecordView,
    Status,
)
from review_sessions.modules.sessions.domain.feedback import (
    FeedbackInput,
    FeedbackPage,
    Scope,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Command,
    Content,
    Data,
    Identifier,
    Model,
    Page,
    Recovery,
    Session,
)

type Apply = Callable[[Session, datetime], None]
# The history action of a write: a constant its application caller names, never from the request.
type Operation = str


class Target(Model):
    """Which session a write changes, the version it was read at, and its retry key."""

    sid: Identifier
    version: int = Field(ge=1)
    retry_key: str = Field(min_length=1, max_length=128)
    notes_seq: int | None = Field(
        default=None,
        ge=0,
        description=(
            "For a write that changes only your private notes: how many note events you had "
            "read (0 for none). Required to share, edit or archive a note; optional to add "
            "one. "
            "`version` is not checked for such a write."
        ),
    )


class Sessions(Protocol):
    async def create(self, actor: Actor, content: Content, retry_key: str) -> Session:
        """A new draft owned by ``actor``; the same retry key returns the same session."""
        ...

    async def list_sessions(self, actor: Actor, cursor: int = 0, limit: int = 50) -> Page:
        """The sessions ``actor`` is a member of."""
        ...

    async def get(self, actor: Actor, sid: str) -> Session:
        """The latest version, for a member."""
        ...

    async def at_version(self, actor: Actor, sid: str, version: int) -> Session:
        """One stored version, for a current member."""
        ...

    async def mutate(self, actor: Actor, target: Target, command: Command) -> Session:
        """Apply a lifecycle, content, membership or item command."""
        ...

    async def recoveries(self, actor: Actor, sid: str) -> list[Recovery]:
        """The caller's own changes that lost a version race, still unsettled.

        Retrying a lost change under its original retry key, once it commits, settles it.
        """
        ...

    async def dismiss_recovery(self, actor: Actor, sid: str, recovery_id: str) -> None:
        """Drop one of the caller's own recoveries, e.g. one re-applied under a new retry key."""
        ...

    async def export_package(self, actor: Actor, sid: str) -> Data:
        """The portable workspace package (schema 3) of one session, for its owner."""
        ...

    async def import_package(self, actor: Actor, package: Data, retry_key: str) -> Session:
        """A package as a new session owned by ``actor``; nothing in it grants access."""
        ...


class Reviews(Protocol):
    """The review use cases over a session: feedback, sign-off and what they derive.

    Every write goes through the session's version check and retry receipt, its history action
    a constant the use case names; every read is the caller's own view (no other member's
    private notes).
    """

    async def record_feedback(
        self, actor: Actor, target: Target, request: FeedbackInput
    ) -> Session:
        """An answer, a comment, both, or a change to the caller's own comment."""
        ...

    async def sign(self, actor: Actor, target: Target, request: SignInput) -> Session:
        """Sign one published revision (human reviewers only)."""
        ...

    async def read_feedback(
        self,
        actor: Actor,
        sid: str,
        *,
        scope: Scope,
        cursor: int,
        limit: int,
        item_id: str | None,
    ) -> FeedbackPage:
        """One page of the shared stream, or of the caller's own private notes."""
        ...

    async def history(self, actor: Actor, sid: str, cursor: int, limit: int) -> HistoryPage:
        """One page of the session's audit history, oldest first, as the caller may see it."""
        ...

    async def get_record(
        self, actor: Actor, sid: str, record_id: str, revision: int | None
    ) -> RecordView:
        """One card, reference or item, in the draft or in a published revision."""
        ...

    async def impacts(
        self, actor: Actor, sid: str, revision: int | None, status: Status | None
    ) -> Impacts:
        """Which decisions a revision's changes affect, and which need re-review."""
        ...

    async def readiness(self, actor: Actor, sid: str, revision: int | None) -> Readiness:
        """Whether a revision can be signed, and what blocks it."""
        ...

    async def handover(self, actor: Actor, sid: str, revision: int | None) -> Data:
        """The read-only handover of one revision."""
        ...

    async def search_items(
        self, actor: Actor, sid: str, query: ItemQuery, cursor: int, limit: int
    ) -> ItemPage:
        """Backlog items matching ``query`` in the draft or a revision, one page at a time."""
        ...
