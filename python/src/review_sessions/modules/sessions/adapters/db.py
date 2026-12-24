"""The session log on Postgres: one row per stored version, never updated.

Concurrent writers are arbitrated by constraints, inside one transaction per write: the primary
key ``(sid, version)`` lets one snapshot win each version, ``(sid, retry_key)`` makes a retry
commit once, and ``sessions_index.sid`` makes a new session ID unique (creates and imports).
Private notes live in ``sessions_notes``, one append-only stream per author and session, outside
every snapshot: the primary key ``(sid, author_id, seq)`` arbitrates an author's own tabs, and
``(sid, author_id, retry_key)`` makes a note-only retry commit once.
``sessions_members`` holds each session's current members, rewritten in the same transaction as
every version, so listing an actor's sessions reads an index instead of every snapshot.
Records are stored as ``json``, not ``jsonb``: it keeps the text, so key order (form definitions,
answers, custom fields) reads back exactly.

A version is stored without its history and revisions, which are append-only rows of their own
(``sessions_events``, ``sessions_revisions``): the snapshot row records how many of each it holds.
The rest of the version (its document) is stored whole at a checkpoint, else as the byte-aware
patch from the version before (``history``). A checkpoint is written when the patches since the
last one, encoded with their paths, or the list elements their replay shifts, reach the
version's own encoded size: rebuilding any version then reads at most about twice the largest
version in its chain, and does about as much work. A published revision keeps no content when
its content is byte-identical to its version's (the case for every revision this server
publishes); otherwise it keeps its own, as an imported package may hold.
"""

import hashlib
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from pydantic import JsonValue, TypeAdapter
from sqlalchemy import ForeignKey, UniqueConstraint, delete, func, select
from sqlalchemy.dialects.postgresql import JSON, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from review_sessions.modules.common.adapters.db import Base, transaction
from review_sessions.modules.sessions.adapters.history import (
    Patch,
    apply,
    encoded,
    patch_bytes,
    step,
)
from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    Content,
    Data,
    NotesChangedError,
    Recovery,
    RetryKeyReusedError,
    Session,
    StaleVersionError,
    State,
    Summary,
)
from review_sessions.modules.sessions.ports.outbound import NoteAppend, Stage

STATES: TypeAdapter[State] = TypeAdapter(State)


class SessionRow(Base):
    """One row per session ID: claimed once, by the write that creates the session."""

    __tablename__ = "sessions_index"

    sid: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime]


class Snapshot(Base):
    """A session at one version. ``retry_key`` is a per-actor digest, never the raw key.

    ``data`` is the version's document (the session without history and revisions) when
    ``whole``, else the patch from the version before. ``base`` is the checkpoint the patches
    since start from; ``chain_bytes`` and ``chain_shift`` what they add up to, this one included.
    ``events`` and ``revisions`` count the history and revisions this version holds.
    """

    __tablename__ = "sessions_snapshots"
    __table_args__ = (UniqueConstraint("sid", "retry_key"),)

    sid: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    retry_key: Mapped[str]
    digest: Mapped[str]
    data: Mapped[JsonValue] = mapped_column(JSON, nullable=False)
    whole: Mapped[bool]
    base: Mapped[int]
    chain_bytes: Mapped[int]
    chain_shift: Mapped[int]
    # Of the history and revisions this version holds (lists_digests); NULL where the
    # migration kept the version's original text, so a write compares rebuilt rows.
    lists_digest: Mapped[str | None]
    title: Mapped[str]
    state: Mapped[str]
    events: Mapped[int]
    revisions: Mapped[int]


class EventRow(Base):
    """One history event of a session, at its place in the history (from 1); never changed."""

    __tablename__ = "sessions_events"

    sid: Mapped[str] = mapped_column(
        ForeignKey("sessions_index.sid", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[Data] = mapped_column(JSON)


class RevisionRow(Base):
    """One published revision, first held by ``version``; never changed.

    ``data`` is the revision with ``content`` null when that content is byte-identical to the
    content of ``version`` (it is read from there), else the revision's own content.
    """

    __tablename__ = "sessions_revisions"

    sid: Mapped[str] = mapped_column(
        ForeignKey("sessions_index.sid", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int]
    data: Mapped[Data] = mapped_column(JSON)


class IndexAdded(Base):
    """An index row that moving history out added, for a session older than the index.

    Written only by that migration, and read only by its downgrade, which removes those rows.
    """

    __tablename__ = "sessions_index_added"

    sid: Mapped[str] = mapped_column(primary_key=True)


class SnapshotText(Base):
    """A snapshot's text from before history moved out, where it cannot be rebuilt exactly.

    Written only by that migration, and read only by its downgrade, which restores the text.
    """

    __tablename__ = "sessions_snapshot_texts"

    sid: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]


class RecoveryRow(Base):
    """A change that lost a version race, readable by its author only."""

    __tablename__ = "sessions_recoveries"
    __table_args__ = (UniqueConstraint("sid", "actor_id", "retry_key"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    sid: Mapped[str] = mapped_column(index=True)
    actor_id: Mapped[str]
    retry_key: Mapped[str] = mapped_column(server_default="")
    at: Mapped[datetime]
    data: Mapped[Data] = mapped_column(JSON)


class RetryClaim(Base):
    """One claim per session and actor-scoped retry key, whichever kind of write makes it.

    A shared write and a private-note write each insert their claim in their own transaction, so
    a key commits exactly one input: the second claim fails on this primary key.
    """

    __tablename__ = "sessions_retries"

    sid: Mapped[str] = mapped_column(primary_key=True)
    retry_key: Mapped[str] = mapped_column(primary_key=True)
    digest: Mapped[str]


class CreateRow(Base):
    """Which session a create made under an actor-scoped retry key: one row per key.

    A create's session ID is random, so a retry finds what its create made here. Only a create
    writes one, in the transaction that claims the session's ID; a racing create under the same
    key fails on this primary key and reads the winner's.
    """

    __tablename__ = "sessions_creates"

    retry_key: Mapped[str] = mapped_column(primary_key=True)
    sid: Mapped[str] = mapped_column(ForeignKey("sessions_index.sid", ondelete="CASCADE"))
    digest: Mapped[str]


class MemberRow(Base):
    """The members of each session's latest version, rewritten by every append: the list's index."""

    __tablename__ = "sessions_members"

    actor_id: Mapped[str] = mapped_column(primary_key=True)
    sid: Mapped[str] = mapped_column(primary_key=True, index=True)


class NoteRow(Base):
    """One private-note event, readable by its author only. Only a note-only write keeps a key."""

    __tablename__ = "sessions_notes"
    __table_args__ = (UniqueConstraint("sid", "author_id", "retry_key"),)

    sid: Mapped[str] = mapped_column(primary_key=True)
    author_id: Mapped[str] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    retry_key: Mapped[str | None]
    digest: Mapped[str | None]
    data: Mapped[Data] = mapped_column(JSON)


async def members(db: AsyncSession, snapshot: Session) -> None:
    """Make ``sessions_members`` hold exactly ``snapshot``'s members (it is the latest version)."""
    current = list(snapshot.members)
    await db.execute(
        delete(MemberRow).where(MemberRow.sid == snapshot.id, MemberRow.actor_id.not_in(current))
    )
    rows = [{"actor_id": actor_id, "sid": snapshot.id} for actor_id in current]
    if rows:
        await db.execute(insert(MemberRow).values(rows).on_conflict_do_nothing())


def note_rows(
    sid: str,
    author_id: str,
    base: int,
    events: Sequence[Response],
    retry: str | None,
    digest: str | None,
) -> list[NoteRow]:
    """The rows of one write: the first carries the retry key and digest, if any."""
    return [
        NoteRow(
            sid=sid,
            author_id=author_id,
            seq=base + n,
            retry_key=retry if n == 1 else None,
            digest=digest if n == 1 else None,
            data=event.model_copy(update={"seq": base + n}).model_dump(mode="json"),
        )
        for n, event in enumerate(events, 1)
    ]


async def settling(db: AsyncSession, sid: str, retry: str) -> None:
    """Serialise, until this transaction ends, everything that commits or keeps under ``retry``.

    A retry key's commit (which settles the author's recovery under it) and the keeping of a
    recovery under it take this lock, so a stale request that pauses before keeping its change
    can never recreate a recovery after the key has committed.
    """
    key = f"retry:{len(sid)}:{sid}:{retry}"
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


async def resolved(db: AsyncSession, sid: str, retry: str) -> None:
    """A committed retry key settles the change its author lost under it: drop that recovery.

    The key is the author's scoped digest, so it can only match the author's own recovery.
    """
    await db.execute(
        delete(RecoveryRow).where(RecoveryRow.sid == sid, RecoveryRow.retry_key == retry)
    )


@dataclass(frozen=True)
class Split:
    """One version as stored: its document apart from its history and revisions."""

    doc: dict[str, JsonValue]
    history: list[JsonValue]
    revisions: list[JsonValue]

    @classmethod
    def of(cls, snapshot: Session) -> Split:
        doc = snapshot.model_dump(mode="json")
        history, revisions = doc.pop("history"), doc.pop("revisions")
        if not isinstance(history, list) or not isinstance(revisions, list):
            msg = "A session dumps its history and revisions as lists"
            raise TypeError(msg)
        return cls(doc=doc, history=history, revisions=revisions)


def document(data: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(data, dict):
        msg = "A stored document is a JSON object"
        raise TypeError(msg)
    return data


def content_of(doc: dict[str, JsonValue]) -> JsonValue:
    return json.loads(encoded(doc["content"]))  # a copy: the replay goes on in place


class Chain:
    """Rebuilds stored documents by replaying patches on the nearest checkpoint, in place."""

    def __init__(self, rows: Sequence[Snapshot]) -> None:
        self.rows = {row.version: row for row in rows}

    @staticmethod
    async def load(db: AsyncSession, sid: str, version: int) -> Chain:
        """The rows from ``version``'s checkpoint up to ``version``."""
        row = await db.get(Snapshot, (sid, version))
        if row is None:
            return Chain([])
        query = (
            select(Snapshot)
            .where(Snapshot.sid == sid, Snapshot.version.between(row.base, version))
            .order_by(Snapshot.version)
        )
        return Chain(list(await db.scalars(query)))

    def document(self, version: int) -> dict[str, JsonValue] | None:
        """``version``'s document, or None when it is not stored; a gap in its chain is an error."""
        row = self.rows.get(version)
        if row is None:
            return None
        doc: JsonValue = json.loads(encoded(self.link(row, row.base).data))
        for number in range(row.base + 1, version + 1):
            link = self.link(row, number)
            if not isinstance(link.data, list):
                raise TypeError(neither(link))
            doc, _ = apply(doc, [document(op) for op in link.data])
        return document(doc)

    def link(self, row: Snapshot, number: int) -> Snapshot:
        """Row ``number`` of ``row``'s chain: never skipped, or the rebuild would lose a write."""
        found = self.rows.get(number)
        if found is None:
            raise RuntimeError(missing_link(row.sid, number, row.version))
        return found


def missing_link(sid: str, number: int, version: int) -> str:
    return f"Session {sid} is missing stored version {number}, which version {version} replays"


def assembled(
    doc: dict[str, JsonValue], events: Sequence[Data], revisions: Sequence[Data]
) -> Session:
    return Session.model_validate({**doc, "revisions": list(revisions), "history": list(events)})


def carried(doc: JsonValue, row: Snapshot) -> JsonValue:
    """``doc`` carried through ``row``: its whole document, or its patch applied."""
    if row.whole:
        return json.loads(encoded(row.data))
    if not isinstance(row.data, list):
        raise TypeError(neither(row))
    doc, _ = apply(doc, [document(op) for op in row.data])
    return doc


def neither(row: Snapshot) -> str:
    return f"Version {row.version} is stored as neither a document nor a patch"


async def contents_at(db: AsyncSession, sid: str, versions: Sequence[int]) -> dict[int, JsonValue]:
    """The content of each of ``versions``, in one forward pass over the rows they need.

    Each stored row is replayed at most once: a version continues from the one before it when
    that is nearer than its own checkpoint, else starts again from the checkpoint.
    """
    found: dict[int, JsonValue] = {}
    doc: JsonValue = None
    at = 0  # the version ``doc`` holds; 0: none yet
    for version in sorted(set(versions)):
        row = await db.get(Snapshot, (sid, version))
        if row is None:
            msg = f"Session {sid} has no stored version {version}"
            raise RuntimeError(msg)
        first = at + 1 if at and row.base <= at else row.base
        query = (
            select(Snapshot)
            .where(Snapshot.sid == sid, Snapshot.version.between(first, version))
            .order_by(Snapshot.version)
        )
        expected = first  # every row from ``first`` to ``version``, none skipped
        for step_row in await db.scalars(query):
            if step_row.version != expected:
                raise RuntimeError(missing_link(sid, expected, version))
            expected += 1
            doc = carried(doc, step_row)
        at = version
        found[version] = content_of(document(doc))
    return found


async def revisions_for(
    db: AsyncSession, sid: str, count: int, version: int, doc: dict[str, JsonValue]
) -> list[Data]:
    """The first ``count`` revisions, each with its content (read from its version if shared)."""
    query = (
        select(RevisionRow)
        .where(RevisionRow.sid == sid, RevisionRow.number <= count)
        .order_by(RevisionRow.number)
    )
    rows = list(await db.scalars(query))
    if len(rows) != count:
        msg = f"Session {sid} is missing a revision row that version {version} counts"
        raise RuntimeError(msg)
    shared = [row.version for row in rows if row.data.get("content") is None]
    contents = await contents_at(db, sid, [v for v in shared if v != version])
    contents[version] = content_of(doc)
    revisions: list[Data] = []
    for row in rows:
        data = dict(row.data)
        if data.get("content") is None:
            data["content"] = contents[row.version]
        revisions.append(data)
    return revisions


async def session_at(db: AsyncSession, sid: str, version: int) -> Session | None:
    chain = await Chain.load(db, sid, version)
    doc = chain.document(version)
    if doc is None:
        return None
    row = chain.rows[version]
    events = select(EventRow.data).where(EventRow.sid == sid, EventRow.position <= row.events)
    history = list(await db.scalars(events.order_by(EventRow.position)))
    if len(history) != row.events:
        msg = f"Session {sid} is missing an event row that version {version} counts"
        raise RuntimeError(msg)
    revisions = await revisions_for(db, sid, row.revisions, version, doc)
    return assembled(doc, history, revisions)


@dataclass(frozen=True)
class Tip:
    """What the next stored version continues from: the version before it, as stored."""

    doc: dict[str, JsonValue] | None = None
    base: int = 0
    chain_bytes: int = 0
    chain_shift: int = 0
    events: int = 0
    revisions: int = 0
    digest: str | None = None  # None: compare with the rows (see Snapshot.lists_digest)
    previous: Split | None = None  # the version before, rebuilt, when there is no digest


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def list_digests(items: Sequence[JsonValue], kept: int) -> tuple[str, str]:
    """The digests of the text of ``items[:kept]`` and of ``items``, exactly as encoded.

    The list is encoded once, and only its new tail besides: ``json.dumps`` joins elements with
    ``", "``, so the earlier list's text is the whole text cut before the tail, closed.
    """
    whole = encoded(list(items))
    if kept == len(items):
        prefix = whole
    elif kept == 0:
        prefix = "[]"
    else:
        tail = encoded(list(items[kept:]))
        prefix = whole[: len(whole) - len(tail) - 1] + "]"
    return sha256(prefix), sha256(whole)


def lists_digests(
    history: Sequence[JsonValue], revisions: Sequence[JsonValue], kept: tuple[int, int]
) -> tuple[str, str]:
    """Digests of a version's history and revisions as encoded: as ``kept`` held, then all.

    Any byte that would read back differently changes them.
    """
    events, held = list_digests(history, kept[0]), list_digests(revisions, kept[1])
    return sha256(events[0] + held[0]), sha256(events[1] + held[1])


# Migration 9b2b58cd468b computes the same digests for the rows it converts: keep them alike.


async def tip(db: AsyncSession, sid: str, version: int) -> Tip:
    chain = await Chain.load(db, sid, version)
    doc = chain.document(version)
    if doc is None:
        return Tip()
    row = chain.rows[version]
    previous = None
    if row.lists_digest is None:
        rebuilt = await session_at(db, sid, version)
        previous = Split.of(rebuilt) if rebuilt is not None else None
    return Tip(
        doc,
        row.base,
        row.chain_bytes,
        row.chain_shift,
        row.events,
        row.revisions,
        row.lists_digest,
        previous,
    )


type Cause = Literal["first", "fallback", "bytes", "shift"]


def checkpoint(before: Tip, patch: Patch | None, shifted: int, size: int) -> Cause | None:
    """Why a version of ``size`` bytes is stored whole after ``before``, or ``None`` if not.

    ``fallback``: no patch rebuilds it exactly. ``bytes``: the chain's patches would pass the
    version's size (A2.1). ``shift``: the chain's list shifts would (A2.2).
    """
    if before.doc is None:
        return "first"
    if patch is None:
        return "fallback"
    if before.chain_bytes + patch_bytes(patch) >= size:
        return "bytes"
    if before.chain_shift + shifted >= size:
        return "shift"
    return None


def stored(
    split: Split, version: int, before: Tip, retry: str, digest: str, held: str
) -> tuple[Snapshot, Tip]:
    """The row for one version, and what the version after it continues from."""
    size = len(encoded(split.doc))
    patch: Patch | None = None
    shifted = 0
    if before.doc is not None:
        patch, shifted = step(before.doc, split.doc)
    added = patch_bytes(patch) if patch is not None else 0
    whole = checkpoint(before, patch, shifted, size) is not None
    base = version if whole else before.base
    chain_bytes, chain_shift = (
        (0, 0) if whole else (before.chain_bytes + added, before.chain_shift + shifted)
    )
    state, title = split.doc["state"], split.doc["title"]
    if not isinstance(state, str) or not isinstance(title, str):
        msg = "A session's state and title are text"
        raise TypeError(msg)
    row = Snapshot(
        sid=str(split.doc["id"]),
        version=version,
        retry_key=retry,
        digest=digest,
        data=split.doc if whole else list(patch or []),
        whole=whole,
        base=base,
        chain_bytes=chain_bytes,
        chain_shift=chain_shift,
        lists_digest=held,
        title=title,
        state=state,
        events=len(split.history),
        revisions=len(split.revisions),
    )
    counts = len(split.history), len(split.revisions)
    after = Tip(split.doc, base, chain_bytes, chain_shift, *counts, held)
    return row, after


class ChangedListsError(ValueError):
    """A version that changes the history or revisions stored before it."""


async def compared(
    db: AsyncSession, split: Split, version: int, before: Tip
) -> tuple[list[EventRow], list[RevisionRow], str]:
    """``appended``, rechecked against the rows when the stored digest alone disagrees.

    The digest is of the text as the model encoded it then. A model that has since gained or
    dropped a field encodes the same events otherwise, so a mismatch is settled against the
    rows read back as the model reads them now: a write never fails for that alone, and a
    changed earlier event or revision still differs from them.
    """
    try:
        return appended(split, version, before)
    except ChangedListsError:
        if before.doc is None or before.previous is not None:
            raise
    rebuilt = await session_at(db, str(split.doc["id"]), version - 1)
    if rebuilt is None:
        msg = f"Version {version - 1} of {split.doc['id']} cannot be read back"
        raise RuntimeError(msg)
    return appended(split, version, replace(before, digest=None, previous=Split.of(rebuilt)))


def appended(
    split: Split, version: int, before: Tip
) -> tuple[list[EventRow], list[RevisionRow], str]:
    """The history and revisions ``split`` adds to what ``before`` held, never a changed one.

    Also returns the digest of all ``split`` holds.
    """
    if len(split.history) < before.events or len(split.revisions) < before.revisions:
        msg = "A version extends its session's history and revisions, never shortens them"
        raise ValueError(msg)
    kept = before.events, before.revisions
    prefix, held = lists_digests(split.history, split.revisions, kept)
    if before.previous is not None:
        old = before.previous
        unchanged = encoded(split.history[: kept[0]]) == encoded(old.history) and encoded(
            split.revisions[: kept[1]]
        ) == encoded(old.revisions)
    else:
        unchanged = prefix == (before.digest or lists_digests([], [], (0, 0))[0])
    if not unchanged:
        msg = "A version extends its session's history and revisions, never changes them"
        raise ChangedListsError(msg)
    sid = str(split.doc["id"])
    events = [
        EventRow(sid=sid, position=position, data=document(event))
        for position, event in enumerate(split.history[before.events :], before.events + 1)
    ]
    shared = encoded(split.doc["content"])
    revisions: list[RevisionRow] = []
    for number, raw in enumerate(split.revisions[before.revisions :], before.revisions + 1):
        data = dict(document(raw))
        if encoded(data.get("content")) == shared:
            data["content"] = None
        revisions.append(RevisionRow(sid=sid, number=number, version=version, data=data))
    return events, revisions, held


@dataclass(frozen=True)
class Appending:
    """What an append writes beside its snapshot: see ``Repository.append``."""

    create: bool = False
    earlier: Sequence[Session] = ()
    notes: NoteAppend | None = None


async def committing(
    db: AsyncSession, snapshot: Session, retry: str, digest: str, how: Appending
) -> None:
    """Write ``snapshot`` (and ``how``'s earlier versions and notes) in ``db``'s transaction."""
    if how.create:
        created = snapshot.history[-1].at
        db.add(SessionRow(sid=snapshot.id, created_at=created))
        await db.flush()
    # An earlier version's key cannot collide with a retry digest (hex, no colon).
    writes = [(old, f"{retry}:{old.version}") for old in how.earlier]
    first = (how.earlier[0] if how.earlier else snapshot).version
    before = Tip() if how.create else await tip(db, snapshot.id, first - 1)
    for version, key in [*writes, (snapshot, retry)]:
        split = Split.of(version)
        events, revisions, held = await compared(db, split, version.version, before)
        row, before = stored(split, version.version, before, key, digest, held)
        db.add(row)
        await db.flush()
        db.add_all([*events, *revisions])
    await settling(db, snapshot.id, retry)
    db.add(RetryClaim(sid=snapshot.id, retry_key=retry, digest=digest))
    await db.flush()
    await resolved(db, snapshot.id, retry)
    await members(db, snapshot)
    if how.notes:
        notes = how.notes
        db.add_all(note_rows(snapshot.id, notes.author_id, notes.base, notes.events, None, None))


class SqlSessions:
    """``ports.outbound.Repository`` on Postgres."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def read(self, sid: str) -> Session | None:
        query = select(func.max(Snapshot.version)).where(Snapshot.sid == sid)
        async with self._sessions() as db:
            latest = await db.scalar(query)
            return await session_at(db, sid, latest) if latest is not None else None

    async def at_version(self, sid: str, version: int) -> Session | None:
        async with self._sessions() as db:
            return await session_at(db, sid, version)

    async def _replayed(
        self, db: AsyncSession, sid: str, last: int
    ) -> AsyncGenerator[tuple[Snapshot, dict[str, JsonValue]]]:
        """Versions 1 to ``last`` with their documents: one streamed query, one replay in place.

        Raises:
            RuntimeError: a version from 1 to ``last`` is missing.
        """
        query = (
            select(Snapshot)
            .where(Snapshot.sid == sid, Snapshot.version <= last)
            .order_by(Snapshot.version)
            .execution_options(yield_per=1)  # a checkpoint is up to 16 MB: hold one
        )
        doc: JsonValue = None
        expected = 1
        rows = await db.stream_scalars(query)
        try:
            async for row in rows:
                if row.version != expected:
                    break
                if row.whole:
                    doc = row.data
                elif isinstance(row.data, list):
                    doc, _ = apply(doc, [document(op) for op in row.data])
                else:  # never the version before passed off as this one
                    raise TypeError(neither(row))
                yield row, document(doc)
                expected += 1
        finally:
            await rows.close()  # the server-side cursor, also when the caller stops early
        if expected != last + 1:
            msg = f"Version {expected} of {sid} is missing from its stored versions"
            raise RuntimeError(msg)

    async def versions(self, sid: str) -> AsyncGenerator[Session]:
        """Every version up to the latest when the stream starts, whatever commits meanwhile.

        History and revisions are append-only and commit with or before the version that
        counts them, so bounding every read by the latest row's counts is one point in time.

        Raises:
            RuntimeError: a stored list is shorter than the versions that count it.
        """
        latest = (
            select(Snapshot.version, Snapshot.events, Snapshot.revisions)
            .where(Snapshot.sid == sid)
            .order_by(Snapshot.version.desc())
            .limit(1)
        )
        async with self._sessions() as db:
            bound = (await db.execute(latest)).one_or_none()
            if bound is None:
                return
            last, events, revision_count = bound
            history = list(
                await db.scalars(
                    select(EventRow.data)
                    .where(EventRow.sid == sid, EventRow.position <= events)
                    .order_by(EventRow.position)
                )
            )
            revision_rows = list(
                await db.scalars(
                    select(RevisionRow)
                    .where(RevisionRow.sid == sid, RevisionRow.number <= revision_count)
                    .order_by(RevisionRow.number)
                )
            )
            if len(history) != events or len(revision_rows) != revision_count:
                msg = f"The stored history of {sid} is shorter than version {last} counts"
                raise RuntimeError(msg)
            revisions: list[Data] = []
            async with aclosing(self._replayed(db, sid, last)) as rebuilt:  # its cursor
                async for row, doc in rebuilt:
                    for held in revision_rows[len(revisions) : row.revisions]:
                        data = dict(held.data)
                        if data.get("content") is None:
                            data["content"] = content_of(doc)
                        revisions.append(data)
                    yield assembled(json.loads(encoded(doc)), history[: row.events], revisions)

    async def stages(self, sid: str) -> AsyncGenerator[Stage]:
        latest = select(func.max(Snapshot.version)).where(Snapshot.sid == sid)
        async with self._sessions() as db:
            last = await db.scalar(latest)
            if last is None:
                return
            async with aclosing(self._replayed(db, sid, last)) as rebuilt:  # its cursor
                async for row, doc in rebuilt:
                    yield Stage(
                        version=row.version,
                        state=STATES.validate_python(doc["state"]),
                        content=Content.model_validate(doc["content"]),
                    )

    async def visible(self, actor_id: str, offset: int, limit: int) -> list[Summary]:
        page = (
            select(MemberRow.sid)
            .where(MemberRow.actor_id == actor_id)
            .order_by(MemberRow.sid)
            .offset(offset)
            .limit(limit)
            .subquery()
        )
        latest = (
            select(Snapshot.sid, func.max(Snapshot.version).label("version"))
            .where(Snapshot.sid.in_(select(page.c.sid)))
            .group_by(Snapshot.sid)
            .subquery()
        )
        query = (
            select(Snapshot.sid, Snapshot.title, Snapshot.version, Snapshot.state)
            .join(
                latest,
                (latest.c.sid == Snapshot.sid) & (latest.c.version == Snapshot.version),
            )
            .order_by(Snapshot.sid)
        )
        async with self._sessions() as db:
            rows = await db.execute(query)
            return [
                Summary.model_validate(
                    {
                        "id": row.sid,
                        "title": row.title,
                        "version": row.version,
                        "state": row.state,
                    }
                )
                for row in rows
            ]

    async def receipt(self, sid: str, retry: str) -> tuple[str, Session] | None:
        query = select(Snapshot.digest, Snapshot.version).where(
            Snapshot.sid == sid, Snapshot.retry_key == retry
        )
        async with self._sessions() as db:
            row = (await db.execute(query)).first()
            if row is None:
                return None
            found = await session_at(db, sid, row.version)
            return (row.digest, found) if found else None

    async def created(self, retry: str) -> tuple[str, Session] | None:
        async with self._sessions() as db:
            row = await db.get(CreateRow, retry)
            if row is None:
                return None
            found = await session_at(db, row.sid, 1)
            return (row.digest, found) if found else None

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
        if earlier and not create:
            msg = "Earlier versions are only written with a new session"
            raise ValueError(msg)
        try:
            async with transaction(self._sessions) as db:
                await committing(db, snapshot, retry, digest, Appending(create, earlier, notes))
        except IntegrityError as error:
            return await self.refused(snapshot, retry, digest, notes, error)
        return snapshot

    async def append_create(self, snapshot: Session, retry: str, digest: str) -> Session:
        try:
            async with transaction(self._sessions) as db:
                await committing(db, snapshot, retry, digest, Appending(create=True))
                db.add(CreateRow(retry_key=retry, sid=snapshot.id, digest=digest))
                await db.flush()
        except IntegrityError as error:
            # The key is looked up first: a racing create under it holds another (random) ID,
            # so nothing about this snapshot's ID would find it. Same input: that create is
            # returned; other input: refused as reused; no create under the key: the ID itself
            # is taken.
            made = await self.created(retry)
            if made is None:  # no create holds the key: the ID itself is taken
                msg = "Another writer committed this version first"
                raise StaleVersionError(msg) from error
            if made[0] != digest:
                msg = "Retry key was used with different input"
                raise RetryKeyReusedError(msg) from error
            return made[1]
        return snapshot

    async def refused(
        self,
        snapshot: Session,
        retry: str,
        digest: str,
        notes: NoteAppend | None,
        error: IntegrityError,
    ) -> Session:
        """An append that lost at commit: an identical retry's receipt, or why it was refused.

        Returns:
            The receipt of an identical retry.

        Raises:
            RetryKeyReusedError: the key committed other input, or a private note.
            NotesChangedError: the author's notes moved on.
            StaleVersionError: another snapshot holds the version, or the ID exists.
        """
        prior = await self.receipt(snapshot.id, retry)
        if prior and prior[0] == digest:
            return prior[1]
        claimed = await self.claim(snapshot.id, retry)
        if prior or (claimed is not None and claimed != digest):
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg) from error
        if claimed is not None:
            msg = "Retry key already committed this input as a private note"
            raise RetryKeyReusedError(msg) from error
        if notes and await self.at_version(snapshot.id, snapshot.version) is None:
            msg = "Your private notes changed: refresh and try again"
            raise NotesChangedError(msg) from error
        msg = "Another writer committed this version first"
        raise StaleVersionError(msg) from error

    async def claim(self, sid: str, retry: str) -> str | None:
        """The digest a retry key committed on ``sid``, by either kind of write."""
        async with self._sessions() as db:
            row = await db.get(RetryClaim, (sid, retry))
            return row.digest if row else None

    async def notes(self, sid: str, author_id: str) -> list[Response]:
        query = (
            select(NoteRow)
            .where(NoteRow.sid == sid, NoteRow.author_id == author_id)
            .order_by(NoteRow.seq)
        )
        async with self._sessions() as db:
            return [Response.model_validate(row.data) for row in await db.scalars(query)]

    async def note_receipt(self, sid: str, author_id: str, retry: str) -> str | None:
        query = select(NoteRow.digest).where(
            NoteRow.sid == sid, NoteRow.author_id == author_id, NoteRow.retry_key == retry
        )
        async with self._sessions() as db:
            return await db.scalar(query)

    async def append_notes(
        self,
        sid: str,
        author_id: str,
        base: int,
        events: Sequence[Response],
        retry: str,
        digest: str,
    ) -> None:
        try:
            async with transaction(self._sessions) as db:
                await settling(db, sid, retry)
                db.add(RetryClaim(sid=sid, retry_key=retry, digest=digest))
                await db.flush()
                await resolved(db, sid, retry)
                db.add_all(note_rows(sid, author_id, base, events, retry, digest))
        except IntegrityError as error:
            prior = await self.note_receipt(sid, author_id, retry)
            if prior == digest:
                return
            if prior is not None or await self.claim(sid, retry) is not None:
                msg = "Retry key was used with different input"
                raise RetryKeyReusedError(msg) from error
            msg = "Your private notes changed: refresh and try again"
            raise NotesChangedError(msg) from error

    async def preserve(self, recovery: Recovery) -> None:
        mine = (RecoveryRow.sid == recovery.sid, RecoveryRow.actor_id == recovery.actor.id)
        row = insert(RecoveryRow).values(
            id=recovery.id,
            sid=recovery.sid,
            actor_id=recovery.actor.id,
            retry_key=recovery.retry,
            at=recovery.at,
            data=recovery.model_dump(mode="json"),
        )
        # A retry keeps one recovery, holding the author's latest attempt (never a silent drop).
        latest = row.on_conflict_do_update(
            index_elements=["sid", "actor_id", "retry_key"],
            set_={"id": row.excluded.id, "at": row.excluded.at, "data": row.excluded.data},
        )
        async with transaction(self._sessions) as db:
            # One author's recoveries on one session are kept and trimmed one transaction at a
            # time: otherwise two concurrent trims each count the other's insert as absent and
            # leave more than the cap. The lock ends with the transaction.
            key = f"recoveries:{len(recovery.sid)}:{recovery.sid}:{recovery.actor.id}"
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
            if recovery.retry:
                await settling(db, recovery.sid, recovery.retry)
                if await db.get(RetryClaim, (recovery.sid, recovery.retry)) is not None:
                    return  # the key has committed since: the change is settled, not lost
            await db.execute(latest)
            newest = (
                select(RecoveryRow.id)
                .where(*mine)
                .order_by(RecoveryRow.at.desc(), RecoveryRow.id.desc())
                .limit(MAX_RECOVERIES)
            )
            await db.execute(delete(RecoveryRow).where(*mine, RecoveryRow.id.not_in(newest)))

    async def dismiss(self, sid: str, actor_id: str, recovery_id: str) -> bool:
        mine = (RecoveryRow.sid == sid, RecoveryRow.actor_id == actor_id)
        async with transaction(self._sessions) as db:
            gone = await db.execute(
                delete(RecoveryRow)
                .where(*mine, RecoveryRow.id == recovery_id)
                .returning(RecoveryRow.id)
            )
            return gone.first() is not None

    async def recoveries(self, sid: str, actor_id: str) -> list[Recovery]:
        query = (
            select(RecoveryRow)
            .where(RecoveryRow.sid == sid, RecoveryRow.actor_id == actor_id)
            .order_by(RecoveryRow.at, RecoveryRow.id)
        )
        async with self._sessions() as db:
            return [Recovery.model_validate(row.data) for row in await db.scalars(query)]
