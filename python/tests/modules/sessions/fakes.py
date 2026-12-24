"""Test doubles for the module's ports. Tests only: the app never falls back to one."""

import itertools
from collections.abc import AsyncGenerator, Sequence

from pydantic import BaseModel

from review_sessions.modules.sessions.domain.feedback import Response
from review_sessions.modules.sessions.domain.models import (
    MAX_RECOVERIES,
    NotesChangedError,
    Recovery,
    RetryKeyReusedError,
    Session,
    StaleVersionError,
    Summary,
)
from review_sessions.modules.sessions.ports.outbound import NoteAppend, Stage


def written(entries: Sequence[BaseModel]) -> list[str]:
    """Each entry as stored: its exact text, so a change of key order alone is a change."""
    return [entry.model_dump_json() for entry in entries]


class MemorySessions:
    """An in-memory ``Repository``: the same append-only rules as the Postgres one."""

    def __init__(self) -> None:
        self.snapshots: dict[str, list[Session]] = {}
        self.receipts: dict[tuple[str, str], tuple[str, Session]] = {}
        # A create's retry key: the digest and first version of the session it made.
        self.creates: dict[str, tuple[str, Session]] = {}
        self.lost: list[Recovery] = []
        self.streams: dict[tuple[str, str], list[Response]] = {}
        self.note_keys: dict[tuple[str, str, str], str] = {}
        self.claims: dict[tuple[str, str], str] = {}

    async def read(self, sid: str) -> Session | None:
        stored = self.snapshots.get(sid)
        return stored[-1].model_copy(deep=True) if stored else None

    async def at_version(self, sid: str, version: int) -> Session | None:
        found = [s for s in self.snapshots.get(sid, []) if s.version == version]
        return found[0].model_copy(deep=True) if found else None

    async def versions(self, sid: str) -> AsyncGenerator[Session]:
        for stored in sorted(self.snapshots.get(sid, []), key=lambda s: s.version):
            yield stored.model_copy(deep=True)

    async def stages(self, sid: str) -> AsyncGenerator[Stage]:
        async for stored in self.versions(sid):
            yield Stage(version=stored.version, state=stored.state, content=stored.content)

    async def visible(self, actor_id: str, offset: int, limit: int) -> list[Summary]:
        latest = [stored[-1] for _, stored in sorted(self.snapshots.items())]
        mine = [s for s in latest if actor_id in s.members]
        return [
            Summary(id=s.id, title=s.title, version=s.version, state=s.state)
            for s in mine[offset : offset + limit]
        ]

    async def receipt(self, sid: str, retry: str) -> tuple[str, Session] | None:
        found = self.receipts.get((sid, retry))
        return (found[0], found[1].model_copy(deep=True)) if found else None

    async def created(self, retry: str) -> tuple[str, Session] | None:
        found = self.creates.get(retry)
        return (found[0], found[1].model_copy(deep=True)) if found else None

    async def append_create(self, snapshot: Session, retry: str, digest: str) -> Session:
        made = self.creates.get(retry)
        if made:
            if made[0] == digest:
                return made[1].model_copy(deep=True)
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg)
        if self.snapshots.get(snapshot.id):
            msg = "Another writer committed this version first"
            raise StaleVersionError(msg)
        # Atomic only because ``append`` never suspends: a racing create cannot slip in between.
        stored = await self.append(snapshot, retry, digest, create=True)
        self.creates[retry] = (digest, stored.model_copy(deep=True))
        return stored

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
        prior = self.receipts.get((snapshot.id, retry))
        if prior:
            if prior[0] == digest:
                return prior[1].model_copy(deep=True)
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg)
        claimed = self.claims.get((snapshot.id, retry))
        if claimed is not None:
            msg = (
                "Retry key was used with different input"
                if claimed != digest
                else "Retry key already committed this input as a private note"
            )
            raise RetryKeyReusedError(msg)
        stored = self.snapshots.setdefault(snapshot.id, [])
        if (create and stored) or any(s.version == snapshot.version for s in stored):
            msg = "Another writer committed this version first"
            raise StaleVersionError(msg)
        if earlier and not create:
            msg = "Earlier versions are only written with a new session"
            raise ValueError(msg)
        chain = [*stored[-1:], *earlier, snapshot]
        for before, after in itertools.pairwise(chain):
            kept = len(before.history), len(before.revisions)
            if written(after.history[: kept[0]]) != written(before.history) or (
                written(after.revisions[: kept[1]]) != written(before.revisions)
            ):
                msg = "A version extends its session's history and revisions, never changes them"
                raise ValueError(msg)
        if notes:
            self._check_base(snapshot.id, notes.author_id, notes.base)
            self._extend(snapshot.id, notes.author_id, notes.base, notes.events)
        stored.extend(old.model_copy(deep=True) for old in earlier)
        stored.append(snapshot.model_copy(deep=True))
        self.receipts[snapshot.id, retry] = (digest, snapshot.model_copy(deep=True))
        self.claims[snapshot.id, retry] = digest
        self.lost = [r for r in self.lost if not (r.sid == snapshot.id and r.retry == retry)]
        return snapshot

    async def preserve(self, recovery: Recovery) -> None:
        if recovery.retry and (recovery.sid, recovery.retry) in self.claims:
            return  # the key has committed since: settled, not lost

        def same(other: Recovery) -> bool:
            return (other.sid, other.actor.id) == (recovery.sid, recovery.actor.id)

        kept = [r for r in self.lost if not (same(r) and r.retry == recovery.retry)]
        kept.append(recovery.model_copy(deep=True))
        mine = sorted((r for r in kept if same(r)), key=lambda r: (r.at, r.id))
        evicted = {r.id for r in mine[: max(0, len(mine) - MAX_RECOVERIES)]}
        self.lost = [r for r in kept if r.id not in evicted]

    async def dismiss(self, sid: str, actor_id: str, recovery_id: str) -> bool:
        before = len(self.lost)
        self.lost = [
            r for r in self.lost if (r.sid, r.actor.id, r.id) != (sid, actor_id, recovery_id)
        ]
        return len(self.lost) < before

    async def recoveries(self, sid: str, actor_id: str) -> list[Recovery]:
        mine = [r for r in self.lost if r.sid == sid and r.actor.id == actor_id]
        return [r.model_copy(deep=True) for r in sorted(mine, key=lambda r: (r.at, r.id))]

    async def notes(self, sid: str, author_id: str) -> list[Response]:
        return [e.model_copy(deep=True) for e in self.streams.get((sid, author_id), [])]

    async def note_receipt(self, sid: str, author_id: str, retry: str) -> str | None:
        return self.note_keys.get((sid, author_id, retry))

    async def append_notes(
        self,
        sid: str,
        author_id: str,
        base: int,
        events: Sequence[Response],
        retry: str,
        digest: str,
    ) -> None:
        prior = self.note_keys.get((sid, author_id, retry))
        if prior is not None:
            if prior == digest:
                return
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg)
        if (sid, retry) in self.claims:
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg)
        self._check_base(sid, author_id, base)
        self._extend(sid, author_id, base, events)
        self.note_keys[sid, author_id, retry] = digest
        self.claims[sid, retry] = digest
        self.lost = [r for r in self.lost if not (r.sid == sid and r.retry == retry)]

    def _check_base(self, sid: str, author_id: str, base: int) -> None:
        if len(self.streams.get((sid, author_id), [])) != base:
            msg = "Your private notes changed: refresh and try again"
            raise NotesChangedError(msg)

    def _extend(self, sid: str, author_id: str, base: int, events: Sequence[Response]) -> None:
        stream = self.streams.setdefault((sid, author_id), [])
        stream.extend(
            e.model_copy(update={"seq": base + n}, deep=True) for n, e in enumerate(events, 1)
        )
