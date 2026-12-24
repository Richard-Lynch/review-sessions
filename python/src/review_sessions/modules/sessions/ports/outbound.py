"""What the sessions service needs from storage: an append-only log of whole snapshots."""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    Content,
    Recovery,
    Session,
    State,
    Summary,
)


@dataclass(frozen=True)
class NoteAppend:
    """Private-note events written in the same transaction as a snapshot (sharing a note)."""

    author_id: str
    base: int
    events: Sequence[Response]


@dataclass(frozen=True)
class Stage:
    """One stored version's state and content, without its history, revisions or feedback."""

    version: int
    state: State
    content: Content


class Repository(Protocol):
    """Stores every version of every session, and each member's private notes beside them.

    A stored version is never changed. ``append`` writes a version: it must be atomic, and it
    arbitrates concurrent writers: of two snapshots at the same ``(id, version)`` only one
    commits. A ``retry`` key commits at most once per session; appending it again with the same
    ``digest`` returns the snapshot it committed.

    Private notes are not in any snapshot, so writing one changes nothing another member reads:
    each author has an append-only stream per session, numbered from 1, that only they read.
    """

    async def read(self, sid: str) -> Session | None:
        """The latest version, or ``None`` for an unknown session."""
        ...

    async def at_version(self, sid: str, version: int) -> Session | None:
        """Exactly the snapshot stored at ``version``, or ``None``."""
        ...

    def versions(self, sid: str) -> AsyncGenerator[Session]:
        """Every snapshot stored for ``sid``, by version, streamed: one query, read as consumed.

        The stream may hold a connection and a cursor until it ends: a caller that may stop early
        (an export does, at its size bound) closes it, with ``contextlib.aclosing``.
        """
        ...

    def stages(self, sid: str) -> AsyncGenerator[Stage]:
        """Each stored version's state and content, by version, streamed as ``versions`` is.

        What an export needs of the earlier versions, without rebuilding each one's history.
        """
        ...

    async def visible(self, actor_id: str, offset: int, limit: int) -> list[Summary]:
        """The latest version of each session ``actor_id`` is a member of, ordered by id."""
        ...

    async def receipt(self, sid: str, retry: str) -> tuple[str, Session] | None:
        """The digest and snapshot a retry key committed, or ``None``."""
        ...

    async def created(self, retry: str) -> tuple[str, Session] | None:
        """The digest and first version of the session a create under ``retry`` made, or ``None``.

        Only ``append_create`` records one; an import never does.
        """
        ...

    async def append_create(self, snapshot: Session, retry: str, digest: str) -> Session:
        """Commit the new session a create made, and record ``retry`` as that create's key.

        As ``append`` with ``create``, in one transaction with the record. If another create
        already recorded ``retry``, nothing is committed: its receipt is returned for the same
        ``digest``.

        Raises:
            StaleVersionError: the session ID exists.
            ConflictError: another create recorded ``retry`` with different input.
        """
        ...

    async def append(
        self,
        snapshot: Session,
        retry: str,
        digest: str,
        *,
        create: bool = False,
        earlier: Sequence[Session] = (),
        notes: NoteAppend | None = None,
    ) -> Session:
        """Commit ``snapshot`` as its version, or return the receipt of an identical retry.

        With ``create``, the session ID must be new, in the same transaction; ``earlier`` (only
        with ``create``) are older versions of the new session committed in that transaction too,
        such as an imported package's history. The receipt is ``snapshot``'s. ``notes`` are
        appended to their author's stream in that transaction too, as ``append_notes`` would.

        Raises:
            StaleVersionError: another snapshot already holds that version (or, with
                ``create``, the session ID exists).
            NotesChangedError: the author's notes moved past ``notes.base`` (nothing committed).
            ConflictError: the retry key committed different input.
        """
        ...

    async def notes(self, sid: str, author_id: str) -> list[Response]:
        """``author_id``'s private-note events on ``sid``, oldest first (``seq`` 1..n)."""
        ...

    async def note_receipt(self, sid: str, author_id: str, retry: str) -> str | None:
        """The digest a note-only write committed under ``retry``, or ``None``."""
        ...

    async def append_notes(
        self,
        sid: str,
        author_id: str,
        base: int,
        events: Sequence[Response],
        retry: str,
        digest: str,
    ) -> None:
        """Append ``events`` to the author's stream at ``seq`` ``base + 1`` onwards, atomically.

        Appending the same ``retry`` again with the same ``digest`` does nothing.

        Raises:
            NotesChangedError: one of those positions is taken (the stream moved past ``base``).
            ConflictError: the retry key committed different input.
        """
        ...

    async def preserve(self, recovery: Recovery) -> None:
        """Keep a change that lost a race, for its author.

        One recovery per author and ``retry`` (a repeat replaces it, so it holds the latest
        attempt); only the author's newest
        ``MAX_RECOVERIES`` on the session are kept, the oldest evicted in the same transaction.
        """
        ...

    async def dismiss(self, sid: str, actor_id: str, recovery_id: str) -> bool:
        """Drop one of ``actor_id``'s recoveries on ``sid``; whether there was one to drop."""
        ...

    async def recoveries(self, sid: str, actor_id: str) -> list[Recovery]:
        """The changes ``actor_id`` lost on ``sid``, oldest first.

        A recovery is gone once its retry key commits: ``append`` and ``append_notes`` drop the
        author's recovery kept under that key, in the transaction that commits it.
        """
        ...


class Directory(Protocol):
    """The actors this server knows, from its trusted configuration (never from a request)."""

    def kind(self, actor_id: str) -> Literal["human", "agent"] | None:
        """Whether ``actor_id`` is a configured human or agent, or ``None`` if unknown."""
        ...
