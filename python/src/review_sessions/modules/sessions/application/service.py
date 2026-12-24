"""Access checks and optimistic, idempotent mutation of whole session snapshots."""

import math
import re
from collections.abc import Awaitable, Generator
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from json import dumps
from typing import Literal, NoReturn
from uuid import uuid4

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from review_sessions.modules.common.ports.outbound import Clock
from review_sessions.modules.sessions.application.canonical import canonical, canonical_change
from review_sessions.modules.sessions.application.feedback import (
    imported_feedback,
    public_feedback,
)
from review_sessions.modules.sessions.domain import feedback
from review_sessions.modules.sessions.domain.backlog import changed, edit, fail, same, validate
from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import PackagedFeedback, Response
from review_sessions.modules.sessions.domain.models import (
    DOTS,
    IDENTIFIER,
    MAX_IDENTIFIER,
    MAX_NOTES,
    MAX_VERSION,
    Actor,
    Command,
    ConflictError,
    Content,
    CreateCollisionError,
    Data,
    Event,
    IdCollisionError,
    Identifier,
    Model,
    NotesChangedError,
    Page,
    Recovery,
    RetryKeyReusedError,
    Revision,
    Role,
    Session,
    StaleVersionError,
    State,
    Version,
)
from review_sessions.modules.sessions.ports.inbound import Apply, Operation, Target
from review_sessions.modules.sessions.ports.outbound import Directory, NoteAppend, Repository

MAX_SESSION_BYTES = 16_000_000
MAX_RECOVERY_BYTES = 2_000_000
# A package carries the whole content of every earlier version that changed, so a session stops
# exporting after roughly this bound divided by its content's size in content-changing writes
# (about two dozen for 1.7 MB of content); writes that grow the content, such as discussion,
# grow the package with their square (about 700 for one small item, extrapolated from the
# measurements in MODULE.md, not measured). Lifting that is a storage and package design
# change: https://github.com/Richard-Lynch/review-sessions/issues/18
MAX_PACKAGE_BYTES = 32_000_000
PACKAGE_UNIT = "bytes of compact UTF-8 JSON"  # what package_bytes measures, in every refusal
MAX_IMPORT_BYTES = 64_000_000
TOO_LARGE_TO_EXPORT = "Session too large to export as one package"
ADDRESSABLE = re.compile(IDENTIFIER)


def addressable(sid: str) -> bool:
    """Whether ``sid`` could name a stored session: a valid identifier, never a dot segment."""
    return bool(ADDRESSABLE.fullmatch(sid)) and len(sid) <= MAX_IDENTIFIER and sid not in DOTS


MAX_NOTES_BYTES = 4_000_000  # one author's private notes on one session
STREAMS = TypeAdapter(dict[str, list[Response]])
NOTE_ATTEMPTS = 3  # a new note that lost a race with the author's own other tab is re-applied
# A JSON NUL escape, not a literal backslash before "u0000" (an even run of backslashes first).
NUL = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")
PAGE_LIMIT = 200
MAX_CURSOR = 1_000_000_000
WRITERS: frozenset[Role] = frozenset({"owner", "editor"})
LIFECYCLE = frozenset({"archive", "reopen", "revise"})
ARCHIVED_OK = frozenset({"reopen", "member"})


class Grant(Model):
    id: Identifier
    role: Role | None


class Past(Model):
    """The state and content at one public history position, where either changed."""

    version: Version
    state: State
    content: Content


class Package(Model):
    """The portable workspace package of one session (not the signed handover).

    It carries content, published revisions, public history, the content of every earlier
    public version and shared feedback, as inert provenance. Private notes are never in the
    session log (they live in each author's own stream), so ``history`` and ``version`` are the
    session's own and say nothing about them. It has no members field: importing grants the
    importer ownership and nothing else.
    """

    format: Literal["review-sessions/workspace"] = "review-sessions/workspace"
    schema_version: Literal[3]
    id: Identifier
    version: Version
    state: State
    content: Content
    revisions: list[Revision]
    history: list[Event]
    past: list[Past]
    feedback: PackagedFeedback


def digest(data: object) -> str:
    return sha256(dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


# Marks a receipt over the input as sent, key order kept, as written from
# https://github.com/Richard-Lynch/review-sessions/pull/36 on.
FINGERPRINT = "v2:"
CANONICAL = "v3:"  # marks a receipt over the canonical input (application/canonical.py)


def fingerprint(data: object) -> str:
    """A ``v2:`` receipt: the input as sent, every key order counting."""
    return FINGERPRINT + sha256(dumps(data, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Input:
    """A write's input as sent and in its canonical form (``application/canonical.py``)."""

    sent: JsonValue
    canonical: JsonValue

    @property
    def identity(self) -> str:
        """The receipt a write stores: ``v3:`` over the canonical form."""
        return CANONICAL + sha256(dumps(self.canonical, allow_nan=False).encode()).hexdigest()


def typed_input(data: JsonValue) -> Input:
    """An input whose canonical form is itself: typed throughout, parsed before it is hashed."""
    return Input(sent=data, canonical=data)


def matches(stored: str, data: Input) -> bool:
    """Is ``data`` the input this receipt names? Each receipt is compared in its own form.

    A ``v3:`` receipt by the canonical form; a ``v2:`` one by the input as sent, every key
    order counting; a bare-hex one by the key-sorted input. ``v2:`` receipts were written from
    https://github.com/Richard-Lynch/review-sessions/pull/36 on, bare hex before it. A receipt
    holds only a hash, so an old one cannot be compared canonically: a reordered resend of a
    write committed under a ``v2:`` receipt stays refused, as it was, while one under a
    bare-hex receipt replays whatever keys moved, as it always did.
    """
    if stored.startswith(CANONICAL):
        return stored == data.identity
    if stored.startswith(FINGERPRINT):
        return stored == fingerprint(data.sent)
    return stored == digest(data.sent)


def scoped(actor: Actor, retry_key: str) -> str:
    """The stored form of a retry key: per actor, and never the raw value."""
    if not retry_key.strip():
        fail("Missing retry key")
    return digest([actor.id, actor.kind, retry_key])


def deny() -> NoReturn:
    msg = "Session access denied"
    raise DeniedError(msg)


@contextmanager
def caller_input() -> Generator[None]:
    """Pydantic's refusal of what the caller sent is an ``InvalidError`` like any other."""
    try:
        yield
    except ValidationError as error:
        raise InvalidError(validation_message(error)) from error


MAX_REPORTED = 5  # validation errors named in one refusal, as the adapters' problem builder
PLAIN_PART = re.compile(r"[A-Za-z0-9_-]{1,64}")


def validation_message(error: ValidationError) -> str:
    """Each failing field and why, at most five, never echoing a key or value the caller chose.

    A location part that is not a short plain name (a key the caller made up) shows as
    ``<field>``; pydantic's messages name the rule, not the input.
    """
    errors = error.errors(include_input=False, include_url=False)

    def where(loc: tuple[int | str, ...]) -> str:
        parts = (
            str(p) if isinstance(p, int) or PLAIN_PART.fullmatch(p) else "<field>" for p in loc
        )
        return ".".join(parts) or "input"

    shown = [f"{where(e['loc'])}: {e['msg']}" for e in errors[:MAX_REPORTED]]
    more = len(errors) - MAX_REPORTED
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def unknown(what: str) -> NoReturn:
    msg = f"Unknown {what}"
    raise UnknownError(msg)


def require_owner(session: Session, actor: Actor) -> None:
    if session.members.get(actor.id) != "owner":
        deny()


def capabilities(role: Role | None) -> frozenset[str]:
    """What a role may do, from the sets that decide it: roles are not a ladder."""
    if role is None:
        return frozenset()
    held = {
        "read": True,
        "write": role in WRITERS,
        "comment": role in feedback.WRITERS,
        "decide": role in feedback.DECIDERS,
        "sign": role in feedback.SIGNERS,
        "own": role == "owner",
    }
    return frozenset(name for name, granted in held.items() if granted)


def grant(
    session: Session, actor: Actor, command: Command, people: Directory | None = None
) -> None:
    """Owners change membership; nobody changes their own.

    A human owner grants, changes and revokes any role. An agent owner may only add a role for
    an actor the trusted ``people`` directory names as human, or change such a human's role to
    one that keeps every capability the old one had (reader to anything, editor to owner): it
    never takes a capability away (a reviewer's decision and signature included), never changes
    a human owner, and so cannot strip the humans of a session; only a human owner revokes or
    demotes. It never grants to an agent, an unknown actor or itself.
    """
    require_owner(session, actor)
    change = Grant.model_validate(command.data)
    if change.id == actor.id:
        fail("Cannot change own membership")
    if actor.kind != "human":
        held = session.members.get(change.id)
        human = people is not None and people.kind(change.id) == "human"
        widens = capabilities(change.role) > capabilities(held)
        if not human or change.role is None or not widens:
            deny()
    if change.role is None:
        session.members.pop(change.id, None)
    else:
        session.members[change.id] = change.role


def lifecycle(session: Session, actor: Actor, command: Command) -> None:
    if command.data:
        fail("Unexpected fields")
    match command.action:
        case "archive":
            require_owner(session, actor)
            session.state = "archived"
        case "reopen":
            require_owner(session, actor)
            if session.state != "archived":
                fail("Invalid transition")
            session.state = "draft"
        case _:
            if session.state != "published":
                fail("Invalid transition")
            session.state = "draft"


def publish(session: Session, actor: Actor, command: Command, at: datetime) -> None:
    if command.data:
        fail("Unexpected fields")
    if session.state != "draft":
        fail("Invalid transition")
    number = len(session.revisions) + 1
    content = session.content.model_copy(deep=True)
    session.revisions.append(Revision(number=number, content=content, at=at, actor=actor))
    session.state = "published"


def replace(session: Session, command: Command) -> None:
    """Replace cards, references and title. Items change only through item commands."""
    content = Content.model_validate(command.data)
    if content.items and not same(
        [item.model_dump(mode="json") for item in content.items],
        [item.model_dump(mode="json") for item in session.content.items],
    ):
        fail("Use item commands")
    content.items = session.content.items
    session.title = content.title
    session.content = content


def apply_command(
    session: Session,
    actor: Actor,
    command: Command,
    at: datetime,
    people: Directory | None = None,
) -> None:
    """One ``change`` command: membership, lifecycle, publish or a content edit."""
    if session.members.get(actor.id) not in WRITERS:
        deny()
    action = command.action
    if action == "member":
        grant(session, actor, command, people)
    elif action in LIFECYCLE:
        lifecycle(session, actor, command)
    elif action == "publish":
        publish(session, actor, command, at)
    else:
        before = session.content.model_copy(deep=True)
        if action == "replace":
            replace(session, command)
        else:
            published = session.state == "published" and session.revisions
            live = session.revisions[-1].number if published else None
            edit(session.content, actor, command, at, live)
        if session.state == "published" and not same_substance(before, session.content):
            session.state = "draft"  # editing a published session forks a new draft


def unlisted(event: Event) -> Event:
    """``event`` as a package carries it: no membership, so no member changes (who was granted)."""
    if "members" not in event.session_changed:
        return event
    rest = {key: value for key, value in event.session_changed.items() if key != "members"}
    return event.model_copy(update={"session_changed": rest})


def session_changes(before: Session, after: Session) -> dict[str, list[str]]:
    """What a write changed on the session itself: members, title and the order of its lists."""
    result: dict[str, list[str]] = {}
    members = [
        f"{member}: {after.members.get(member, 'removed')}"
        for member in sorted(before.members.keys() | after.members.keys())
        if before.members.get(member) != after.members.get(member)
    ]
    if members:
        result["members"] = members
    if (before.title, before.content.title) != (after.title, after.content.title):
        result["title"] = [after.content.title]
    order = []
    for name in ("cards", "references", "items"):
        old = [row.id for row in getattr(before.content, name)]
        new = [row.id for row in getattr(after.content, name)]
        kept = set(old) & set(new)
        if [i for i in old if i in kept] != [i for i in new if i in kept]:
            order.append(name)
    if order:
        result["order"] = order
    return result


def same_version(left: tuple[str, Content], right: tuple[str, Content]) -> bool:
    """Whether two stored versions hold one state and one content, JSON type by type."""
    return left[0] == right[0] and same(
        left[1].model_dump(mode="json"), right[1].model_dump(mode="json")
    )


def same_substance(left: Content, right: Content) -> bool:
    """Whether two contents agree outside their discussion threads, JSON type by type."""
    return same(substance(left).model_dump(mode="json"), substance(right).model_dump(mode="json"))


def substance(content: Content) -> Content:
    """``content`` without its discussion threads: talking about a revision does not change it."""
    bare = content.model_copy(deep=True)
    for item in bare.items:
        item.discussion = []
        item.updated_at = item.created_at
    return bare


def storable(text: str) -> str:
    """``text`` (serialized JSON), refused if it holds a NUL character, which jsonb cannot store."""
    if NUL.search(text):
        fail("Text must not contain NUL characters")
    return text


def encoded(value: BaseModel | Data) -> bytes:
    """``value`` as stored: UTF-8 JSON, refused as invalid input if storage could not hold it.

    A lone surrogate (half of a UTF-16 pair) passes a JSON-valued field but has no UTF-8 form: it
    is refused here, where NUL is, never left to fail as a fault on write or read back.
    """
    try:
        text = (
            value.model_dump_json()
            if isinstance(value, BaseModel)
            else dumps(value, ensure_ascii=False)
        )
        data = text.encode()
    except ValueError:  # PydanticSerializationError and UnicodeEncodeError are both ValueErrors
        fail("Text must be valid Unicode: no unpaired surrogates")
    storable(text)
    return data


def whole(value: object) -> None:
    """Refuse a lone surrogate or a non-finite number anywhere in a caller's value, keys included.

    Checked on the value as received: a JSON dump would replace a surrogate in a key with U+FFFD
    and store something other than what the caller sent, without a word. NaN and infinity have no
    JSON form (``1e400`` is valid JSON that parses to infinity): refused as input, never left to
    fail as a fault in the digest or on storage.
    """
    if isinstance(value, float) and not math.isfinite(value):
        fail("Numbers must be finite: no NaN or infinity")
    elif isinstance(value, str):
        try:
            value.encode()
        except UnicodeEncodeError:
            fail("Text must be valid Unicode: no unpaired surrogates")
    elif isinstance(value, dict):
        for key, item in value.items():
            whole(key)
            whole(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            whole(item)


def sized(session: Session) -> Session:
    if len(encoded(session)) > MAX_SESSION_BYTES:
        fail("Session too large: archive it and start a new one")
    return session


def view(session: Session, actor: Actor, mine: list[Response]) -> Session:
    """What ``actor`` reads: the stored (shared) snapshot plus only their own private notes.

    No snapshot holds a private note, so nothing in it differs by who else wrote notes.
    """
    return with_notes(session, actor, mine)


def with_notes(session: Session, actor: Actor, mine: list[Response]) -> Session:
    """``session`` with ``actor``'s notes as its private feedback, in the full feedback shape."""
    stream: list[JsonValue] = [event.model_dump(mode="json") for event in mine]
    shared = shared_feedback(session.feedback)
    feedback: Data = {
        "events": shared.pop("events", []),
        "private": {actor.id: stream} if stream else {},
        "signatures": shared.pop("signatures", []),
        **shared,
    }
    return session.model_copy(update={"feedback": feedback}, deep=True)


def shared_feedback(data: Data) -> Data:
    """The feedback any member reads: no private streams, and no empty defaults."""
    return {
        key: value
        for key, value in data.items()
        if key != "private" and not (same(value, []) or same(value, {}))
    }


def new_notes(session: Session, actor: Actor, mine: list[Response]) -> list[Response]:
    """Take the private notes out of ``session`` (after ``apply``): those it added to ``mine``.

    A write only appends to its author's own stream; anything else is refused.
    """
    private = STREAMS.validate_python(session.feedback.get("private") or {})
    session.feedback = shared_feedback(session.feedback)
    if set(private) - {actor.id}:
        fail("A write changes only its author's private notes")
    stream = private.get(actor.id, [])
    if stream[: len(mine)] != mine:
        fail("Private notes are append-only")
    return stream[len(mine) :]


def bounded_notes(mine: list[Response], added: list[Response]) -> None:
    """Every write that adds notes keeps the author's stream within its limits, NUL-free."""
    if len(mine) + len(added) > MAX_NOTES:
        fail(f"Too many private notes on this session (at most {MAX_NOTES} per author)")
    size = sum(len(encoded(event)) for event in [*mine, *added])
    if size > MAX_NOTES_BYTES:
        limit = f"{MAX_NOTES_BYTES:,}"
        fail(f"Private notes too large: at most {limit} bytes per author on one session, in all")


def same_shared(before: Session, after: Session) -> bool:
    """Whether ``after`` changes nothing any other member reads."""
    keep = {"version", "history", "feedback"}
    unchanged = same(
        before.model_dump(mode="json", exclude=keep), after.model_dump(mode="json", exclude=keep)
    )
    return unchanged and same(shared_feedback(before.feedback), shared_feedback(after.feedback))


def inert(package: Package, owner: Actor) -> list[Session]:
    """Each public version of the package as a snapshot, its records marked as imported.

    Earlier versions carry no feedback and only the importer's ownership. Their stored size is
    bounded as they are built (``MAX_IMPORT_BYTES`` in all), so a small package cannot expand
    into an unbounded number of large snapshots.
    """
    history = [event.model_copy(update={"imported": True}) for event in package.history]
    revisions = [
        revision.model_copy(update={"imported": True, "content": mark(revision.content)})
        for revision in package.revisions
    ]
    snapshots: list[Session] = []
    past = iter(package.past)
    current = next(past)
    upcoming = next(past, None)
    published = 0
    total = 0
    for event in history:
        if upcoming and upcoming.version == event.version:
            current, upcoming = upcoming, next(past, None)
        published += event.action == "publish"
        content = mark(current.content)
        snapshot = Session(
            id=package.id,
            version=event.version,
            title=content.title,
            state=current.state,
            members={owner.id: "owner"},
            content=content,
            revisions=revisions[:published],
            history=history[: event.version],
        )
        total += len(sized(snapshot).model_dump_json().encode())
        if total > MAX_IMPORT_BYTES:
            fail("Package too large")
        snapshots.append(snapshot)
    return snapshots


def mark(content: Content) -> Content:
    marked = content.model_copy(deep=True)
    for item in marked.items:
        item.discussion = [entry.model_copy(update={"imported": True}) for entry in item.discussion]
    return marked


def too_large_to_export() -> str:
    return f"{TOO_LARGE_TO_EXPORT}: it would exceed {MAX_PACKAGE_BYTES:,} {PACKAGE_UNIT}"


def package_bytes(data: Data) -> int:
    """A package's size as the server exports it and a client sends it: compact UTF-8 JSON.

    Export and import measure with this one function, so what exports here imports here.
    """
    return len(dumps(data, separators=(",", ":"), ensure_ascii=False).encode())


def bounded(package: Data) -> Data:
    if package_bytes(package) > MAX_PACKAGE_BYTES:
        fail(f"Package too large: over {MAX_PACKAGE_BYTES:,} {PACKAGE_UNIT}")
    return package


IDENTITY = frozenset({"id", "created_at", "updated_at"})


def check_package(package: Package) -> None:
    contents = [package.content, *(r.content for r in package.revisions)]
    contents.extend(past.content for past in package.past)
    if any(IDENTITY - item.model_fields_set for content in contents for item in content.items):
        fail("Package items must carry their id, created_at and updated_at")
    validate(package.content)
    for number, revision in enumerate(package.revisions, 1):
        if revision.number != number:
            fail("Invalid revision order")
        validate(revision.content)
    if package.state == "published" and (
        not package.revisions or not same_substance(package.revisions[-1].content, package.content)
    ):
        fail("Invalid published content")
    if len(package.history) != package.version or any(
        event.version != number for number, event in enumerate(package.history, 1)
    ):
        fail("Invalid history")
    if sum(event.action == "publish" for event in package.history) != len(package.revisions):
        fail("Invalid revision order")
    if any("members" in event.session_changed for event in package.history):
        fail("Invalid history: a package carries no membership")
    check_past(package)


def check_past(package: Package) -> None:
    """The earlier versions: from 1, strictly ordered, within the history, ending at the current."""
    positions = [past.version for past in package.past]
    if not positions or positions[0] != 1 or positions != sorted(set(positions)):
        fail("Invalid earlier versions")
    last = package.past[-1]
    if positions[-1] > package.version or not same_version(
        (last.state, last.content), (package.state, package.content)
    ):
        fail("Invalid earlier versions")
    for past in package.past:
        validate(past.content)


def admit(actor: Actor, current: Session, operation: Operation, payload: Data) -> tuple[str, str]:
    """The write's operation and history action, once the actor may make it here."""
    role = current.members[actor.id]
    if role == "reader" or (operation == "change" and role not in WRITERS):
        deny()
    action = str(payload.get("action")) if operation == "change" else operation
    if current.state == "archived" and not (operation == "change" and action in ARCHIVED_OK):
        fail("Archived session")
    return operation, action


class Service:
    """Implements ``ports.inbound.Sessions`` over a ``Repository`` and a ``Clock``.

    Grants by agent owners also need the trusted ``Directory`` of actors: without one, an agent
    owner grants nothing.
    """

    def __init__(self, repo: Repository, clock: Clock, people: Directory | None = None) -> None:
        self.repo = repo
        self.clock = clock
        self.people = people

    async def get(self, actor: Actor, sid: str) -> Session:
        return await self.seen(await self.load(actor, sid), actor)

    async def seen(self, session: Session, actor: Actor) -> Session:
        """``view``, with the actor's own notes read from the repository."""
        return view(session, actor, await self.repo.notes(session.id, actor.id))

    async def load(self, actor: Actor, sid: str) -> Session:
        """The raw latest snapshot, for a member (internal: never returned unredacted)."""
        if not addressable(sid):
            unknown("session")  # never sent to storage: an ID no session can have
        session = await self.repo.read(sid)
        if session is None:
            unknown("session")
        if actor.id not in session.members:
            deny()
        return session

    async def at_version(self, actor: Actor, sid: str, version: int) -> Session:
        await self.load(actor, sid)
        if not 1 <= version <= MAX_VERSION:
            unknown("version")
        session = await self.repo.at_version(sid, version)
        if session is None:
            unknown("version")
        return await self.seen(session, actor)

    async def list_sessions(self, actor: Actor, cursor: int = 0, limit: int = 50) -> Page:
        if not 0 <= cursor <= MAX_CURSOR or not 1 <= limit <= PAGE_LIMIT:
            fail("Invalid page")  # never sent to storage: an offset no listing reaches
        rows = await self.repo.visible(actor.id, cursor, limit + 1)
        more = len(rows) > limit
        return Page(sessions=rows[:limit], next_cursor=cursor + limit if more else None)

    async def recoveries(self, actor: Actor, sid: str) -> list[Recovery]:
        await self.load(actor, sid)
        return await self.repo.recoveries(sid, actor.id)

    async def dismiss_recovery(self, actor: Actor, sid: str, recovery_id: str) -> None:
        await self.load(actor, sid)
        if not await self.repo.dismiss(sid, actor.id, recovery_id):
            unknown("recovery")

    async def create(self, actor: Actor, content: Content, retry_key: str) -> Session:
        if content.items:
            fail("Add items with add_item or import_package")
        validate(content)
        retry = scoped(actor, retry_key)
        at = self.clock.now()
        session = Session(
            id=str(uuid4()),  # random: nobody can work out in advance which ID a create takes
            title=content.title,
            content=content,
            members={actor.id: "owner"},
            history=[Event(actor=actor, at=at, action="create", version=1)],
        )
        data = typed_input(["create", content.model_dump(mode="json")])
        prior = await self.repo.created(retry)
        if prior is not None:
            if not matches(prior[0], data):
                msg = "Retry key was used with different input"
                raise RetryKeyReusedError(msg)
            return await self.receipted(actor, prior[1])
        try:
            stored = await self.repo.append_create(sized(session), retry, data.identity)
        except RetryKeyReusedError:
            # Another create under this key committed meanwhile, at its own ID. With other input
            # the refusal stands: that half is reached whenever two creates race with different
            # input. The replay half is defence for a future receipt form, and cannot be reached
            # today: a create committed meanwhile stores ``v3:``, which the adapter compares
            # exactly and returns itself; an older form comes only from the upgrade's backfill,
            # which commits in the transaction that makes the table; and the old code writes no
            # create receipt at all.
            raced = await self.repo.created(retry)
            if raced is None or not matches(raced[0], data):
                raise
            stored = raced[1]
        except StaleVersionError as error:
            # The random ID is already taken (vanishingly rare): nothing was kept, and the same
            # request again takes another ID.
            msg = "Session ID collision: this create's session ID is already taken"
            raise CreateCollisionError(msg) from error
        return await self.receipted(actor, stored)

    async def receipted(self, actor: Actor, stored: Session) -> Session:
        """A create or import result, possibly a retry's receipt: only for a current member.

        A receipt is the snapshot as it was committed; whoever has since lost access to the
        session reads nothing from it by repeating the old request.
        """
        await self.load(actor, stored.id)
        return await self.seen(stored, actor)

    async def mutate(self, actor: Actor, target: Target, command: Command) -> Session:
        whole(command.data)

        def apply(session: Session, at: datetime) -> None:
            apply_command(session, actor, command, at, self.people)

        return await self.write(actor, target, "change", command.model_dump(mode="json"), apply)

    async def write(
        self, actor: Actor, target: Target, operation: Operation, payload: Data, apply: Apply
    ) -> Session:
        """Run ``apply`` on the latest snapshot under the version check and retry receipt.

        ``apply`` gets a copy holding the actor's own private notes and the time of this write;
        it raises to refuse the change. ``operation`` is a constant each application caller
        names, never a label from the request. Not on any port: only application code
        (``mutate`` and the ``Reviews`` use cases) calls it.

        A write that changes only the actor's private notes stores no snapshot: no version, no
        history event, no recovery, and ``target.version`` is not checked (``notes_seq`` is), so
        nothing another member reads moves and nobody else's write can conflict with it.
        """
        current = await self.load(actor, target.sid)
        whole(payload)  # refused before anything, a kept recovery included, can hold it
        encoded(payload)
        retry = scoped(actor, target.retry_key)
        typed = canonical_change(payload) if operation == "change" else payload
        data = Input([target.version, operation, payload], [target.version, operation, typed])
        replay = await self.replay(actor, current, retry, data)
        identity = data.identity
        if replay is not None:
            return replay
        operation, action = admit(actor, current, operation, payload)
        attempt = 1
        while True:
            mine = await self.repo.notes(target.sid, actor.id)
            at = self.clock.now()
            session = with_notes(current, actor, mine)
            try:
                with caller_input():
                    apply(session, at)
                    validate(session.content)
            except InvalidError, ConflictError:
                # Refused on a newer snapshot than the caller read: that is a lost race, and the
                # change is kept. A refusal of access is never kept (DeniedError propagates).
                if current.version != target.version:
                    await self.keep(actor, target, operation, payload, at)
                raise
            added = new_notes(session, actor, mine)
            bounded_notes(mine, added)
            if not added or not same_shared(current, session):
                break
            noted = self.note_only(actor, target, mine, added, retry, identity)
            try:
                return await self.settled(
                    actor, current, retry, data, self.shown(noted, actor, current)
                )
            except NotesChangedError as error:
                if target.notes_seq is not None or attempt == NOTE_ATTEMPTS:
                    return await self.replayed(actor, current, retry, data, error)
            attempt += 1
            current = await self.load(actor, target.sid)
        if current.version != target.version:
            await self.keep(actor, target, operation, payload, at)
        session.version += 1
        session.history.append(
            Event(
                actor=actor,
                at=at,
                action=action,
                version=session.version,
                changed=changed(current.content, session.content),
                session_changed=session_changes(current, session),
            )
        )
        notes = NoteAppend(actor.id, len(mine), added) if added else None
        stored = self.repo.append(sized(session), retry, identity, notes=notes)
        try:
            return await self.settled(
                actor, current, retry, data, self.shown(stored, actor, current)
            )
        except StaleVersionError:
            await self.keep(actor, target, operation, payload, at)

    async def shown(
        self, append: Awaitable[Session | None], actor: Actor, current: Session
    ) -> Session:
        """What the actor sees after ``append``: its snapshot, or ``current`` if it stores none."""
        stored = await append
        return await self.seen(current if stored is None else stored, actor)

    async def settled(
        self, actor: Actor, current: Session, retry: str, data: Input, write: Awaitable[Session]
    ) -> Session:
        """``write``'s result, or the replay of a matching write that committed meanwhile.

        If the repository refuses ``write`` as reusing its key, what committed under that key is
        checked with the same rule as before the append. The repository compares receipts as
        exact strings, so a receipt in an older form (``v2:`` or bare hex), committed between
        this write's ``replay`` and its append, is only matched here.
        """
        try:
            return await write
        except RetryKeyReusedError as error:
            return await self.replayed(actor, current, retry, data, error)

    async def replayed(
        self, actor: Actor, current: Session, retry: str, data: Input, error: Exception
    ) -> Session:
        """The replay of a write that committed under this key meanwhile, else ``error``.

        A note-only resend that names ``notes_seq`` and races its twin finds its notes changed
        by that very twin: what committed under its key decides, as for a refused append.
        """
        replay = await self.replay(actor, current, retry, data)
        if replay is None:
            raise error
        return replay

    async def replay(
        self, actor: Actor, current: Session, retry: str, data: Input
    ) -> Session | None:
        """What an earlier write under this retry key returned, if there was one."""
        prior = await self.repo.receipt(current.id, retry)
        noted = await self.repo.note_receipt(current.id, actor.id, retry)
        committed = prior[0] if prior else noted
        if committed is None:
            return None
        if not matches(committed, data):
            msg = "Retry key was used with different input"
            raise RetryKeyReusedError(msg)
        return await self.seen(prior[1] if prior else current, actor)

    async def note_only(
        self,
        actor: Actor,
        target: Target,
        mine: list[Response],
        added: list[Response],
        retry: str,
        fingerprint: str,
    ) -> None:
        """Append a write that changes only the actor's notes, checked against ``notes_seq``."""
        if target.notes_seq is None and any(event.action != "add" for event in added):
            fail(
                "Editing or archiving a private note needs notes_seq: how many note events you read"
            )
        if target.notes_seq is not None and target.notes_seq != len(mine):
            msg = "Your private notes changed: refresh and try again"
            raise NotesChangedError(msg)
        await self.repo.append_notes(target.sid, actor.id, len(mine), added, retry, fingerprint)

    async def keep(
        self, actor: Actor, target: Target, operation: str, payload: Data, at: datetime
    ) -> NoReturn:
        """Preserve a change that lost the race (if small enough), then refuse it.

        The repository keeps one per retry and the author's newest ``MAX_RECOVERIES``.
        """
        if len(encoded(payload)) > MAX_RECOVERY_BYTES:
            msg = "Version conflict: your change was too large to keep. Refresh and re-apply it."
            raise StaleVersionError(msg)
        await self.repo.preserve(
            Recovery(
                sid=target.sid,
                actor=actor,
                at=at,
                base_version=target.version,
                operation=operation,
                payload=payload,
                retry=scoped(actor, target.retry_key),
            )
        )
        msg = "Version conflict: your change was kept for recovery. Refresh and re-apply it."
        raise StaleVersionError(msg)

    async def export_package(self, actor: Actor, sid: str) -> Data:
        session = await self.load(actor, sid)
        require_owner(session, actor)
        past: list[Past] = []
        total = 0
        # Streamed, one version's state and content at a time: the package bound stops the read,
        # never all of it in memory first. Versions newer than the one loaded are not exported.
        wanted = [event.version for event in session.history]
        read: list[int] = []
        async with aclosing(self.repo.stages(sid)) as stream:
            async for earlier in stream:
                if len(read) == len(wanted):
                    break
                read.append(earlier.version)
                if earlier.version != wanted[len(read) - 1]:
                    msg = f"Session {sid} has no stored version {wanted[len(read) - 1]}"
                    raise RuntimeError(msg)
                if not past or not same_version(
                    (past[-1].state, past[-1].content), (earlier.state, earlier.content)
                ):
                    entry = Past(
                        version=earlier.version, state=earlier.state, content=earlier.content
                    )
                    total += len(entry.model_dump_json().encode())
                    if total > MAX_PACKAGE_BYTES:
                        fail(too_large_to_export())
                    past.append(entry)
        if len(read) != len(wanted):
            msg = f"Session {sid} has no stored version {wanted[len(read)]}"
            raise RuntimeError(msg)
        package = Package(
            schema_version=3,
            id=session.id,
            version=session.version,
            state=session.state,
            content=session.content,
            revisions=session.revisions,
            history=[unlisted(event) for event in session.history],
            past=past,
            feedback=PackagedFeedback.model_validate(public_feedback(session.feedback)),
        )
        data = package.model_dump(mode="json")
        if package_bytes(data) > MAX_PACKAGE_BYTES:
            fail(too_large_to_export())
        check_package(Package.model_validate(data))  # what exports here imports here
        try:
            inert(package, actor)  # the import's own bound: what exports here imports here
        except InvalidError as error:
            msg = (
                f"{TOO_LARGE_TO_EXPORT}: an import would rebuild more than "
                f"{MAX_IMPORT_BYTES:,} bytes of versions"
            )
            raise InvalidError(msg) from error
        return data

    async def import_package(self, actor: Actor, package: Data, retry_key: str) -> Session:
        whole(package)
        with caller_input():
            parsed = Package.model_validate(bounded(package))
        check_package(parsed)
        retry = scoped(actor, retry_key)
        # The raw input, not the parsed model: defaults with ID or clock factories differ per call.
        data = Input(["import", package], ["import", canonical(Package, package)])
        prior = await self.repo.receipt(parsed.id, retry)
        if prior and matches(prior[0], data):
            return await self.receipted(actor, prior[1])
        event = Event(actor=actor, at=self.clock.now(), action="import", version=parsed.version + 1)
        earlier = inert(parsed, actor)
        last = earlier[-1]
        session = last.model_copy(
            update={
                "version": event.version,
                "history": [*last.history, event],
                "feedback": imported_feedback(
                    parsed.feedback.model_dump(mode="json"),
                    revisions={r.number: r.content for r in parsed.revisions},
                ),
            }
        )
        try:
            stored = await self.repo.append(
                sized(session), retry, data.identity, create=True, earlier=earlier
            )
            return await self.seen(stored, actor)
        except RetryKeyReusedError:
            raced = await self.repo.receipt(parsed.id, retry)  # one committed meanwhile
            if raced is None or not matches(raced[0], data):
                raise
            return await self.receipted(actor, raced[1])
        except StaleVersionError as error:
            msg = "Session ID collision: a session with this ID already exists"
            raise IdCollisionError(msg) from error
