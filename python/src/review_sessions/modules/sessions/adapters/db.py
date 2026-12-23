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
"""

from collections.abc import AsyncGenerator, Sequence
from datetime import datetime

from sqlalchemy import UniqueConstraint, delete, func, select
from sqlalchemy.dialects.postgresql import JSON, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from review_sessions.modules.common.adapters.db import Base, transaction
from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    Data,
    NotesChangedError,
    Recovery,
    RetryKeyReusedError,
    Session,
    StaleVersionError,
    Summary,
)
from review_sessions.modules.sessions.ports.outbound import NoteAppend


class SessionRow(Base):
    """One row per session ID: claimed once, by the write that creates the session."""

    __tablename__ = "sessions_index"

    sid: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime]


class Snapshot(Base):
    """A whole session at one version. ``retry_key`` is a per-actor digest, never the raw key."""

    __tablename__ = "sessions_snapshots"
    __table_args__ = (UniqueConstraint("sid", "retry_key"),)

    sid: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    retry_key: Mapped[str]
    digest: Mapped[str]
    data: Mapped[Data] = mapped_column(JSON)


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


class SqlSessions:
    """``ports.outbound.Repository`` on Postgres."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def read(self, sid: str) -> Session | None:
        query = select(Snapshot).where(Snapshot.sid == sid).order_by(Snapshot.version.desc())
        async with self._sessions() as db:
            row = await db.scalar(query.limit(1))
            return Session.model_validate(row.data) if row else None

    async def at_version(self, sid: str, version: int) -> Session | None:
        async with self._sessions() as db:
            row = await db.get(Snapshot, (sid, version))
            return Session.model_validate(row.data) if row else None

    async def versions(self, sid: str) -> AsyncGenerator[Session]:
        query = (
            select(Snapshot.data)
            .where(Snapshot.sid == sid)
            .order_by(Snapshot.version)
            .execution_options(yield_per=1)  # rows are up to 16 MB: hold one
        )
        async with self._sessions() as db:
            rows = await db.stream_scalars(query)
            try:
                async for data in rows:
                    yield Session.model_validate(data)
            finally:
                await rows.close()  # the server-side cursor, also when the caller stops early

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
            select(
                Snapshot.sid,
                Snapshot.data["title"].as_string().label("title"),
                Snapshot.version,
                Snapshot.data["state"].as_string().label("state"),
            )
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
        query = select(Snapshot).where(Snapshot.sid == sid, Snapshot.retry_key == retry)
        async with self._sessions() as db:
            row = await db.scalar(query)
            return (row.digest, Session.model_validate(row.data)) if row else None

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
                if create:
                    created = snapshot.history[-1].at
                    db.add(SessionRow(sid=snapshot.id, created_at=created))
                    await db.flush()
                # An earlier version's key cannot collide with a retry digest (hex, no colon).
                rows = [(old, f"{retry}:{old.version}") for old in earlier]
                for row, key in [*rows, (snapshot, retry)]:
                    db.add(
                        Snapshot(
                            sid=row.id,
                            version=row.version,
                            retry_key=key,
                            digest=digest,
                            data=row.model_dump(mode="json"),
                        )
                    )
                await settling(db, snapshot.id, retry)
                db.add(RetryClaim(sid=snapshot.id, retry_key=retry, digest=digest))
                await db.flush()
                await resolved(db, snapshot.id, retry)
                await members(db, snapshot)
                if notes:
                    rows = note_rows(
                        snapshot.id, notes.author_id, notes.base, notes.events, None, None
                    )
                    db.add_all(rows)
        except IntegrityError as error:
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
        return snapshot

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
