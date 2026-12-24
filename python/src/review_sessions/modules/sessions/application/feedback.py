"""Answers and comments: the shared stream in ``Session.feedback``, and each author's notes.

``feedback = {"events": [...], "private": {actor_id: [...]}, "signatures": [...]}`` as a read
sees it.

- ``events`` is the shared stream every member reads, stored in the session's snapshot.
- ``private`` is only the calling actor's own note stream, stored apart from every snapshot (in
  its author's own rows) and added for that actor on each read (``service.with_notes``). No
  snapshot holds a private note, so a note never takes a place, a sequence number or a count in
  anyone else's reads. Packages and exports drop ``private`` entirely (``public_feedback``).
- Every write appends: an edit or an archive is a new event naming the original ``comment_id``;
  the original stays. Each stream numbers its events ``seq`` 1, 2, 3... with no gaps, and a
  reader resumes after the last ``seq`` it has.
- Anchors are Unicode code points (Python ``str`` indexes; scalar values), end-exclusive, on the
  anchored field's text in the anchored revision. A browser converts from UTF-16 indexes. An
  anchor never moves: when a later revision changes the text, readers see ``anchor_status`` "stale"
  and the original quote, never a guess at a new position.

``record`` is the ``apply`` of ``Service.write``: one write holds the choice and the comment
together, or neither (a private comment's note is stored in the same transaction), and the
write's retry receipt makes an identical retry one effect.
"""

from collections.abc import Callable, Mapping
from datetime import datetime

from pydantic import JsonValue

from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    DECIDERS,
    MAX_PAGE,
    WRITERS,
    AgentCannotDecideError,
    AnchorMovedError,
    DecisionFinalError,
    Feedback,
    FeedbackInput,
    FeedbackPage,
    PackagedFeedback,
    Response,
    RevisionClosedError,
    Scope,
    load,
    store,
)
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Card,
    Content,
    Data,
    Item,
    NotesChangedError,
    Reference,
    Session,
    unique_id,
)


def public_feedback(feedback: Data) -> Data:
    """The package's feedback: the shared stream alone."""
    return PackagedFeedback(events=Feedback.model_validate(feedback).events).model_dump(mode="json")


def _imported_problem(
    event: Response,
    seen: set[str],
    revisions: Mapping[int, Content],
    indexes: dict[int, dict[str, Record]],
) -> str:
    """Why one packaged event cannot be imported, or "" if it can.

    ``indexes``: each revision's records by ID, built the first time an event needs it.
    """
    where = f"Feedback event {event.seq}"
    problem = ""
    if event.id in seen:
        problem = f"{where} repeats event id {event.id}"
    elif event.revision not in revisions:
        problem = f"{where} answers revision {event.revision}, which the package does not hold"
    else:
        if event.revision not in indexes:
            indexes[event.revision] = record_index(revisions[event.revision])
        index = indexes[event.revision]
        if event.item_id not in index:
            problem = f"{where} is on {event.item_id}, not in revision {event.revision}"
        elif event.anchor is not None:
            text = field_text(index[event.item_id], event.anchor.field)
            span = text[event.anchor.start : event.anchor.end] if text is not None else None
            if span != event.anchor.quote:
                problem = (
                    f"{where} quotes text that is not at its anchor in revision {event.revision}"
                )
    return problem


def _comment_problem(event: Response, authors: dict[str, Actor], archived: set[str]) -> str:
    """A packaged comment event the live path never writes to the shared stream."""
    cid = event.comment_id or ""
    where = f"Feedback event {event.seq}"
    problem = ""
    if not cid:
        problem = f"{where} is a comment without a comment_id"
    elif event.action == "share":
        problem = f"{where} is a share, which is never part of the shared stream"
    elif event.action == "add":
        if cid != event.id or cid in authors or not event.comment:
            problem = f"{where} adds comment {cid} out of order"
        authors[cid] = event.actor
    elif authors.get(cid) != event.actor:
        problem = f"{where} changes comment {cid} before its author wrote it"
    elif cid in archived:
        problem = f"{where} changes comment {cid} after it was archived"
    elif event.action == "archive":
        archived.add(cid)
    return problem


def imported_feedback(feedback: Data, *, revisions: Mapping[int, Content]) -> Data:
    """A package's shared stream as inert provenance: never a live answer or comment of yours.

    Refused (InvalidError, nothing written) unless the stream is whole: sequence numbers 1..n in
    order, unique event ids, comments changed only after they exist and by their author, and,
    every event on a packaged revision (``revisions``, by number) and record, with its anchor
    still at its quote.
    """
    shared = PackagedFeedback.model_validate(feedback)
    seen: set[str] = set()
    authors: dict[str, Actor] = {}
    archived: set[str] = set()
    indexes: dict[int, dict[str, Record]] = {}
    for position, event in enumerate(shared.events, 1):
        if event.seq != position:
            msg = (
                f"Feedback sequence must run 1..n in order: event {position} has seq {event.seq}."
                " Export the package again from its source; nothing was imported."
            )
            raise InvalidError(msg)
        problem = (
            f"Feedback event {event.seq} is private; a package carries only shared feedback"
            if event.private
            else _imported_problem(event, seen, revisions, indexes)
        )
        is_comment = event.action != "add" or event.comment is not None or bool(event.comment_id)
        if not problem and is_comment:
            problem = _comment_problem(event, authors, archived)
        if problem:
            msg = f"{problem}. Export the package again from its source; nothing was imported."
            raise InvalidError(msg)
        seen.add(event.id)
    events = [event.model_copy(update={"imported": True}) for event in shared.events]
    return Feedback(events=events).model_dump(mode="json")


def latest_revision(session: Session) -> int:
    return session.revisions[-1].number if session.revisions else 0


def revision_content(session: Session, number: int) -> Content | None:
    return next((r.content for r in session.revisions if r.number == number), None)


type Record = Card | Reference | Item


def record_index(content: Content) -> dict[str, Record]:
    """Every record of ``content`` by ID: one walk, for a call that looks up many."""
    return {record.id: record for record in (*content.cards, *content.references, *content.items)}


def field_text(record: Record | None, field: str) -> str | None:
    """The text of one field of a record (read in place, not copied), or ``None``."""
    value = getattr(record, field, None) if record is not None else None
    return value if isinstance(value, str) else None


def source_text(content: Content, item_id: str, field: str) -> str | None:
    """The text of one field of one record, or ``None``."""
    found = (r for r in (*content.cards, *content.references, *content.items) if r.id == item_id)
    return field_text(next(found, None), field)


def record_ids(content: Content) -> set[str]:
    return {r.id for r in (*content.cards, *content.references, *content.items)}


def _check_target(session: Session, request: FeedbackInput) -> Content:
    latest = latest_revision(session)
    if session.state != "published" or request.revision != latest:
        msg = (
            f"Revision {request.revision} is not open for feedback: the session is "
            f"{session.state} at revision {latest}. Refresh and respond to the latest revision."
        )
        raise RevisionClosedError(msg)
    content = session.revisions[-1].content
    if request.item_id not in record_ids(content):
        msg = f"Unknown item {request.item_id} in revision {latest}."
        raise UnknownError(msg)
    return content


def _check_anchor(content: Content, request: FeedbackInput) -> None:
    anchor = request.anchor
    if anchor is None:
        return
    text = source_text(content, request.item_id, anchor.field)
    if text is None or text[anchor.start : anchor.end] != anchor.quote:
        msg = (
            "The anchor's quote is not at that range of the field. Offsets are Unicode code "
            "points, end-exclusive; re-select the text in the current revision."
        )
        raise AnchorMovedError(msg)


def _own_comment(feedback: Feedback, actor: Actor, comment_id: str) -> Response:
    """The latest state of the actor's own comment, from either stream."""
    streams = [feedback.events, feedback.private.get(actor.id, [])]
    found = [e for stream in streams for e in stream if e.comment_id == comment_id]
    if not found or found[0].imported or found[0].actor != actor:
        msg = f"Unknown comment {comment_id}: you can change only your own comments."
        raise UnknownError(msg)
    latest = found[-1]  # one stream holds a comment and all its changes, in order
    if latest.action == "archive":
        msg = f"Comment {comment_id} is archived."
        raise InvalidError(msg)
    if latest.action == "share":
        msg = (
            f"Note {comment_id} is shared; change its shared copy instead, which is your "
            "comment in the shared stream."
        )
        raise InvalidError(msg)
    return latest


def _append(feedback: Feedback, event: Response) -> None:
    stream = feedback.private.setdefault(event.actor.id, []) if event.private else feedback.events
    stream.append(event.model_copy(update={"seq": len(stream) + 1}))


def decidable(content: Content) -> set[str]:
    """What takes a decision: question cards, and backlog items (epics, issues, tasks)."""
    return {c.id for c in content.cards if c.kind == "question"} | {i.id for i in content.items}


def _add(
    feedback: Feedback,
    actor: Actor,
    role: str,
    request: FeedbackInput,
    at: datetime,
    content: Content,
) -> None:
    if request.comment_id:
        msg = "A new comment takes no comment_id; edit, archive or share name the original."
        raise InvalidError(msg)
    if not request.choice and not request.comment:
        msg = "Send a choice, a comment, or both."
        raise InvalidError(msg)
    if (request.anchor or request.private) and not request.comment:
        msg = "An anchor or private visibility needs comment text."
        raise InvalidError(msg)
    base = {"seq": 1, "at": at, "actor": actor, "item_id": request.item_id}
    if request.choice:
        if actor.kind != "human":
            msg = "Only a human owner or reviewer records a decision; an agent comments."
            raise AgentCannotDecideError(msg)
        if role not in DECIDERS:
            msg = "Only a human owner or reviewer records a decision; comment instead."
            raise DeniedError(msg)
        if request.item_id not in decidable(content):
            msg = "Decide on a question or a backlog item; use a comment for other records."
            raise InvalidError(msg)
        _append(feedback, Response(**base, revision=request.revision, choice=request.choice))
    if request.comment:
        event = Response(
            **base,
            revision=request.revision,
            comment=request.comment,
            anchor=request.anchor,
            private=request.private,
        )
        _append(feedback, event.model_copy(update={"comment_id": event.id}))


def _change(
    feedback: Feedback, actor: Actor, request: FeedbackInput, at: datetime, notes_seq: int | None
) -> None:
    if not request.comment_id or request.choice or request.anchor or request.private:
        msg = "Edit, archive and share take the original comment_id only; they keep its anchor."
        raise InvalidError(msg)
    if (request.action == "edit") != bool(request.comment):
        msg = "An edit needs the replacement text; archive and share take none."
        raise InvalidError(msg)
    previous = _own_comment(feedback, actor, request.comment_id)
    if previous.item_id != request.item_id:
        msg = f"Comment {request.comment_id} is on {previous.item_id}, not {request.item_id}."
        raise UnknownError(msg)
    if request.action == "share":
        if not previous.private:
            msg = "Only a private note can be shared; it is copied, the note stays private."
            raise InvalidError(msg)
        mine = len(feedback.private.get(actor.id, []))
        if notes_seq is None:
            msg = "Sharing a note needs notes_seq: how many note events you read"
            raise InvalidError(msg)
        if notes_seq != mine:  # share only the text the author saw
            msg = "Your private notes changed: refresh and try again"
            raise NotesChangedError(msg)
        copy = Response(
            seq=1,
            at=at,
            actor=actor,
            item_id=previous.item_id,
            revision=previous.revision,
            comment=previous.comment,
            anchor=previous.anchor,
        )
        _append(feedback, copy.model_copy(update={"comment_id": copy.id}))
        # The mark in the author's own stream: one write, so the copy and the mark are stored
        # in one transaction, and the note can no longer change (its copy can).
        mark = previous.model_copy(update={"seq": 1, "at": at, "action": "share", "comment": None})
        _append(feedback, mark.model_copy(update={"id": unique_id()}))
        return
    _append(
        feedback,
        Response(
            seq=1,
            at=at,
            actor=actor,
            item_id=previous.item_id,
            revision=previous.revision,
            action=request.action,
            comment=request.comment,
            comment_id=previous.comment_id,
            anchor=previous.anchor,
            private=previous.private,
        ),
    )


def record(
    session: Session,
    actor: Actor,
    request: FeedbackInput,
    at: datetime,
    notes_seq: int | None = None,
) -> None:
    """Append one feedback write to ``session`` (``Service.write``'s ``apply``), or refuse it.

    ``notes_seq`` is the write target's: the one copy every note change reads.
    """
    role = session.members.get(actor.id)
    if role not in WRITERS:
        msg = "Readers cannot respond; ask the owner for the reviewer role."
        raise DeniedError(msg)
    content = _check_target(session, request)
    _check_anchor(content, request)
    feedback = load(session)
    if request.choice and any(sig.revision == request.revision for sig in feedback.signatures):
        msg = (
            f"Revision {request.revision} is signed, so its decisions are final. "
            "Revise and publish a new revision to change a decision; comments are still open."
        )
        raise DecisionFinalError(msg)
    if request.action == "add":
        _add(feedback, actor, role, request, at, content)
    else:
        _change(feedback, actor, request, at, notes_seq)
    store(session, feedback)


def annotator(session: Session) -> Callable[[Response], Response]:
    """Mark each event's ``anchor_status``: is its quote still at its range in the latest revision?

    One index of that revision's records serves every event of the call, built the first time
    an event has an anchor.
    """
    index: dict[str, Record] | None = None

    def annotate(event: Response) -> Response:
        nonlocal index
        if event.anchor is None or not session.revisions:
            return event
        if index is None:
            index = record_index(session.revisions[-1].content)
        text = field_text(index.get(event.item_id), event.anchor.field)
        span = text[event.anchor.start : event.anchor.end] if text is not None else None
        exact = span == event.anchor.quote
        return event.model_copy(update={"anchor_status": "exact" if exact else "stale"})

    return annotate


def visible(session: Session, actor: Actor) -> list[Response]:
    """Everything ``actor`` may read: the shared stream, then their own private notes."""
    feedback = load(session)
    mine = feedback.private.get(actor.id, [])
    annotate = annotator(session)
    return [annotate(event) for event in (*feedback.events, *mine)]


def page(
    session: Session,
    actor: Actor,
    *,
    scope: Scope = "shared",
    cursor: int = 0,
    limit: int = 50,
    item_id: str | None = None,
) -> FeedbackPage:
    """Events after ``cursor`` in one stream (``private`` is the reader's own), oldest first."""
    if not 1 <= limit <= MAX_PAGE or cursor < 0:
        msg = f"limit must be 1..{MAX_PAGE} and cursor at least 0."
        raise InvalidError(msg)
    feedback = load(session)
    stream = feedback.events if scope == "shared" else feedback.private.get(actor.id, [])
    after = [e for e in stream if e.seq > cursor and (item_id is None or e.item_id == item_id)]
    chosen = after[:limit]
    more = len(after) > limit
    return FeedbackPage(
        events=list(map(annotator(session), chosen)),
        next_cursor=chosen[-1].seq if more else None,
    )


def latest_answers(session: Session, up_to: int) -> dict[str, Response]:
    """Each item's latest live decision recorded on a revision ``<= up_to``."""
    answers: dict[str, Response] = {}
    for event in load(session).events:
        if event.choice and not event.imported and event.revision <= up_to:
            answers[event.item_id] = event
    return answers


def json_events(events: list[Response]) -> list[JsonValue]:
    return [event.model_dump(mode="json") for event in events]
