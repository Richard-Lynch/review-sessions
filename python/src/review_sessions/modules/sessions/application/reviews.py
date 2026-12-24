"""The review use cases (``ports.inbound.Reviews``): feedback, sign-off and what they derive.

Writes go through ``Service.write``, so each one is under the session's version check and retry
receipt, and its history action is decided on the snapshot being written. Reads start from the
caller's own view of the session (``Service.get``: no other member's private notes).
"""

from datetime import datetime

from review_sessions.modules.sessions.application.decisions import (
    handover,
    history_page,
    impacts,
    readiness,
    sign,
)
from review_sessions.modules.sessions.application.feedback import page, record
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.backlog import search
from review_sessions.modules.sessions.domain.decisions import (
    HistoryPage,
    Impacts,
    ItemPage,
    ItemQuery,
    Readiness,
    RecordView,
    Status,
)
from review_sessions.modules.sessions.domain.errors import InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    MAX_PAGE,
    FeedbackInput,
    FeedbackPage,
    Scope,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import Actor, Content, Data, Session
from review_sessions.modules.sessions.ports.inbound import Target


def _content(session: Session, revision: int | None) -> Content:
    """The draft (``revision`` None) or one published revision's content."""
    if revision is None:
        return session.content
    found = next((r for r in session.revisions if r.number == revision), None)
    if found is None:
        msg = f"Unknown revision {revision}."
        raise UnknownError(msg)
    return found.content


class ReviewService:
    """Implements ``Reviews`` over the session service."""

    def __init__(self, sessions: Service) -> None:
        self.sessions = sessions

    async def record_feedback(
        self, actor: Actor, target: Target, request: FeedbackInput
    ) -> Session:
        def apply(session: Session, at: datetime) -> None:
            record(session, actor, request, at, notes_seq=target.notes_seq)

        return await self.sessions.write(actor, target, "feedback", request.payload(), apply)

    async def sign(self, actor: Actor, target: Target, request: SignInput) -> Session:
        def apply(session: Session, at: datetime) -> None:
            sign(session, actor, request, at)

        return await self.sessions.write(actor, target, "sign", request.payload(), apply)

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
        session = await self.sessions.get(actor, sid)
        return page(session, actor, scope=scope, cursor=cursor, limit=limit, item_id=item_id)

    async def history(self, actor: Actor, sid: str, cursor: int, limit: int) -> HistoryPage:
        return history_page(await self.sessions.get(actor, sid), cursor, limit)

    async def get_record(
        self, actor: Actor, sid: str, record_id: str, revision: int | None
    ) -> RecordView:
        content = _content(await self.sessions.get(actor, sid), revision)
        for found in (*content.cards, *content.references, *content.items):
            if found.id == record_id:
                return RecordView(revision=revision, record=found)
        msg = f"Unknown record {record_id}."
        raise UnknownError(msg)

    async def impacts(
        self, actor: Actor, sid: str, revision: int | None, status: Status | None
    ) -> Impacts:
        return impacts(await self.sessions.get(actor, sid), revision, status)

    async def readiness(self, actor: Actor, sid: str, revision: int | None) -> Readiness:
        return readiness(await self.sessions.get(actor, sid), revision)

    async def handover(self, actor: Actor, sid: str, revision: int | None) -> Data:
        return handover(await self.sessions.get(actor, sid), revision)

    async def search_items(
        self, actor: Actor, sid: str, query: ItemQuery, cursor: int, limit: int
    ) -> ItemPage:
        """Matching items in record order, from offset ``cursor``."""
        if not 1 <= limit <= MAX_PAGE or cursor < 0:
            msg = f"limit must be 1..{MAX_PAGE} and cursor at least 0."
            raise InvalidError(msg)
        found = search(_content(await self.sessions.get(actor, sid), query.revision), query)
        end = cursor + limit
        return ItemPage(
            revision=query.revision,
            items=found[cursor:end],
            total=len(found),
            next_cursor=end if end < len(found) else None,
        )
