"""What REST and MCP both serve: each contract operation once, over the use-case port.

The two interface adapters only resolve the caller (``auth.py``) and shape transport; every rule
lives in the port's implementation and in ``application/``. Errors leave as ``ProblemError``.
"""

import json
import re
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import Annotated, Literal, Self

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ModelWrapValidatorHandler,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from review_sessions.modules.sessions.adapters.auth import TokenActors, UnauthenticatedError
from review_sessions.modules.sessions.adapters.commands import ChangeCommand, to_command
from review_sessions.modules.sessions.application.decisions import (
    SessionView,
    render_html,
    session_view,
)
from review_sessions.modules.sessions.application.service import Package, bounded
from review_sessions.modules.sessions.domain.decisions import (
    HistoryPage,
    Impacts,
    ItemPage,
    ItemQuery,
    Readiness,
    RecordView,
    Status,
)
from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    RETRY_KEY,
    AgentCannotDecideError,
    AgentCannotSignError,
    AlreadySignedError,
    AnchorMovedError,
    DecisionFinalError,
    FeedbackInput,
    FeedbackPage,
    RevisionClosedError,
    Scope,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import (
    MAX_COUNT,
    Actor,
    ConflictError,
    Content,
    CreateCollisionError,
    Data,
    IdCollisionError,
    Identifier,
    Model,
    NotesChangedError,
    Page,
    Recovery,
    RetryKeyReusedError,
    Revision,
    Session,
    StaleVersionError,
)
from review_sessions.modules.sessions.ports.inbound import Reviews, Sessions, Target
from review_sessions.problem import RECOVERY, ProblemError, invalid_request

RetryKey = Field(min_length=1, max_length=128, description=RETRY_KEY)


# Working examples, shown in OpenAPI and MCP discovery and run by the contract tests.
EXAMPLE_CONTENT: Data = {
    "title": "Gallery audio guide",
    "cards": [{"id": "Q1", "kind": "question", "title": "Which tour ships first?"}],
}
EXAMPLE_PACKAGE: Data = {
    "format": "review-sessions/workspace",
    "schema_version": 3,
    "id": "audio-guide-copy",
    "version": 1,
    "state": "draft",
    "content": {
        "title": "Gallery audio guide",
        "cards": [{"id": "Q1", "kind": "question", "title": "Which tour ships first?"}],
    },
    "revisions": [],
    "history": [
        {
            "actor": {"id": "ada.owner", "kind": "human"},
            "at": "2026-04-01T09:00:00Z",
            "action": "create",
            "version": 1,
        }
    ],
    "past": [
        {
            "version": 1,
            "state": "draft",
            "content": {
                "title": "Gallery audio guide",
                "cards": [{"id": "Q1", "kind": "question", "title": "Which tour ships first?"}],
            },
        }
    ],
    "feedback": {"events": []},
}
EXAMPLE_OWNER = Actor(id="ada.owner", kind="human")


def example_view() -> Data:
    """A working response example: the example draft as its owner reads it, built by the code."""
    draft = Session(
        id="audio-guide",
        title="Gallery audio guide",
        members={EXAMPLE_OWNER.id: "owner"},
        content=Content.model_validate(EXAMPLE_CONTENT),
    )
    return session_view(draft, EXAMPLE_OWNER).model_dump(mode="json")


class CreateInput(Model):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"content": EXAMPLE_CONTENT, "retry_key": "audio-create"}]}
    )

    content: Content
    retry_key: str = RetryKey


class ActionInput(Model):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"version": 1, "retry_key": "audio-publish", "data": {}}]}
    )

    version: int = Field(ge=1, le=MAX_COUNT)
    retry_key: str = RetryKey
    data: Data = Field(default_factory=dict)


class ChangeInput(Model):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version": 1,
                    "retry_key": "audio-reviewer",
                    "command": {
                        "action": "member",
                        "data": {"id": "cleo.reviewer", "role": "reviewer"},
                    },
                }
            ]
        }
    )

    version: int = Field(ge=1, le=MAX_COUNT)
    retry_key: str = RetryKey
    command: ChangeCommand


def _bounded_first(value: object) -> object:
    """A package's size bounds apply before the (costly) validation of its shape."""
    if not isinstance(value, dict):
        return value
    try:
        return bounded(value)
    except InvalidError as error:  # a ValueError, so every framework reports the caller's 422
        raise ValueError(str(error)) from None


class ImportedPackage(Package):
    """A package as a caller sent it: validated as a Package, and kept exactly as sent.

    The service checks and fingerprints what the caller sent, never a re-serialised copy:
    defaults would invent ids and timestamps, hiding a package's missing identity and making
    an identical retry look different.
    """

    _sent: Data = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _keep_what_was_sent(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        package = handler(data)
        if isinstance(data, dict):
            package.keep(_SENT.validate_python(data))
        return package

    def keep(self, sent: Data) -> None:
        self._sent = sent

    def as_sent(self) -> Data:
        return self._sent or self.model_dump(mode="json")


_SENT: TypeAdapter[Data] = TypeAdapter(Data)

# The workspace package as a caller sends it: bounded first, then validated, on every interface.
type BoundedPackage = Annotated[ImportedPackage, BeforeValidator(_bounded_first)]


class ImportInput(Model):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"package": EXAMPLE_PACKAGE, "retry_key": "audio-import"}]}
    )

    package: BoundedPackage
    retry_key: str = RetryKey


class Recoveries(Model):
    recoveries: list[Recovery]


class ExportFile(Model):
    """A handover file: its media type, a suggested name and its exact text."""

    format: Literal["html", "json"]
    media_type: str
    filename: str
    text: str


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")  # a session id may hold quotes or ";"

MEDIA = {"html": "text/html; charset=utf-8", "json": "application/json"}


# The documented errors, in order (first match wins), with their status and a
# fallback detail. Nothing else is translated: a builtin error (a KeyError, a ValueError from a
# stored row) is a bug or a fault, and reaches the client only as the generic 500.
TRANSLATED: tuple[tuple[type[Exception], int, str], ...] = (
    (UnauthenticatedError, 401, ""),
    (DeniedError, 403, "Session access denied."),
    (UnknownError, 404, "Not found."),
    (ConflictError, 409, ""),
    (InvalidError, 422, ""),
)


# What to do next after each kind of 409 (first match wins; subclasses before ConflictError).
CONFLICT_RECOVERY: tuple[tuple[type[ConflictError], str], ...] = (
    (
        StaleVersionError,
        RECOVERY[409],
    ),
    (
        NotesChangedError,
        (
            "Re-read your private notes, then re-apply the change under the same retry key with the"
            " notes_seq you read."
        ),
    ),
    (
        CreateCollisionError,
        "Create again under a new retry key; nothing was kept under this one.",
    ),
    (
        RevisionClosedError,
        "Reload the session and act on its latest published revision, with a new retry key.",
    ),
    (
        AlreadySignedError,
        (
            "Nothing to do: your signature stands. To sign a change, the owner revises and"
            " publishes a new revision."
        ),
    ),
    (
        DecisionFinalError,
        "Comment instead, or ask the owner to revise and publish a new revision to decide on.",
    ),
    (
        AnchorMovedError,
        "Re-read the item and re-select the quoted text in the latest revision.",
    ),
    (
        RetryKeyReusedError,
        (
            "A write under this retry key already committed: find out whether it was this one"
            " before any new write. Re-read the session; after a create, resend the original"
            " create (its content, under this key), which returns its session, or list your"
            " sessions; after an import, read the session with the package's ID. If your change"
            " is there, it landed and there is nothing to do. If it is not, the session's history"
            " lists every committed change to the shared session with its actor and version: find"
            " your own write there. A private note is not in it: read your own notes instead"
            " (feedback with scope private)."
            " To get the committed write's result, resend under this key the input exactly as the"
            " attempt that committed sent it: its `version` included (after a version conflict,"
            " the version you re-applied it at), and any free-form value with its keys in the"
            " order first sent: an item's `custom`, a project's `fields`, a form's definitions"
            " and answers, and in a package each history event's `changed` and"
            " `session_changed`. Use a new retry key only for a change you mean as a different"
            " write, after re-reading."
        ),
    ),
    (
        IdCollisionError,
        (
            "A session with this ID already exists: read it. If it is your own earlier import, it"
            " landed and there is nothing to import again. If it is not, and you mean a separate"
            " session, give the package a new ID: importing under a new package ID makes a second"
            " session."
        ),
    ),
)


# What to do next after a refusal no role can lift (a 403 that "ask for a role" would mislead).
HUMAN_ONLY_RECOVERY: tuple[tuple[type[DeniedError], str], ...] = (
    (
        AgentCannotSignError,
        "Ask a human reviewer to sign; an agent can prepare the revision and comment.",
    ),
    (
        AgentCannotDecideError,
        "Send the same text as a comment, without a choice; a human owner or reviewer decides.",
    ),
)


def recovery_text(error: Exception) -> str | None:
    kinds = (*CONFLICT_RECOVERY, *HUMAN_ONLY_RECOVERY)
    found = (text for kind, text in kinds if isinstance(error, kind))
    return next(found, None)


@contextmanager
def problems() -> Generator[None]:
    """Translate the port's documented errors into the one error shape; anything else is a 500."""
    try:
        yield
    except ProblemError:
        raise
    except Exception as error:
        for kind, status, fallback in TRANSLATED:
            if isinstance(error, kind):
                raise ProblemError(status, str(error) or fallback, recovery_text(error)) from error
        raise


@contextmanager
def caller_input() -> Generator[None]:
    """Validate what the caller sent: a failure here is their 422.

    Only around the adapter's own parsing of a request: a ValidationError anywhere else (a
    stored row that no longer validates) is a fault, and so the generic 500.
    """
    try:
        yield
    except ValidationError as error:
        raise invalid_request(error.errors()) from error  # the first few, and how many more


_IDENTIFIER: TypeAdapter[str] = TypeAdapter(Identifier)


def _id(value: str, name: str) -> str:
    """A session or record id from a path or a tool argument: a 422 unless it is a plain segment.

    Checked before any read or write reaches storage, so a NUL or a slash never does. The
    refusal names the parameter (``sid``, ``record_id``, ``recovery_id``), never the value.
    """
    try:
        return _IDENTIFIER.validate_python(value)
    except ValidationError as error:
        named = [{**e, "loc": (name, *e["loc"])} for e in error.errors()]
        raise invalid_request(named) from error


def _target(sid: str, version: int, retry_key: str, notes_seq: int | None = None) -> Target:
    """The write's target, validated inside the error translation: a bad ID is a 422."""
    with caller_input():
        return Target(sid=sid, version=version, retry_key=retry_key, notes_seq=notes_seq)


class Gateway:
    """The contract's operations for an authenticated caller."""

    def __init__(self, use_cases: Sessions, reviews: Reviews, tokens: TokenActors) -> None:
        self.use_cases = use_cases
        self.reviews = reviews
        self.tokens = tokens

    def actor(self, authorization: list[str]) -> Actor:
        with problems():
            return self.tokens.actor(authorization)

    async def _run[T](self, call: Callable[[], Awaitable[T]]) -> T:
        with problems():
            return await call()

    async def _view(self, actor: Actor, session: Session) -> SessionView:
        with problems():
            return session_view(session, actor)

    async def list_sessions(self, actor: Actor, cursor: int, limit: int) -> Page:
        return await self._run(lambda: self.use_cases.list_sessions(actor, cursor, limit))

    async def create_session(self, actor: Actor, body: CreateInput) -> SessionView:
        session = await self._run(
            lambda: self.use_cases.create(actor, body.content, body.retry_key)
        )
        return await self._view(actor, session)

    async def get_session(self, actor: Actor, sid: str) -> SessionView:
        sid = _id(sid, "sid")
        return await self._view(actor, await self._run(lambda: self.use_cases.get(actor, sid)))

    async def change_session(self, actor: Actor, sid: str, body: ChangeInput) -> SessionView:
        sid = _id(sid, "sid")
        target = _target(sid, body.version, body.retry_key)
        session = await self._run(
            lambda: self.use_cases.mutate(actor, target, to_command(body.command))
        )
        return await self._view(actor, session)

    async def apply_action(
        self, actor: Actor, sid: str, action: str, body: ActionInput
    ) -> SessionView:
        sid = _id(sid, "sid")
        with caller_input():  # a bad action name is the caller's 422, not a server error
            command: dict[str, JsonValue] = {"action": action, "data": body.data}
            change = ChangeInput.model_validate(
                {"version": body.version, "retry_key": body.retry_key, "command": command}
            )
        return await self.change_session(actor, sid, change)

    async def record_feedback(self, actor: Actor, sid: str, body: FeedbackInput) -> SessionView:
        sid = _id(sid, "sid")
        target = _target(sid, body.version, body.retry_key, body.notes_seq)
        session = await self._run(lambda: self.reviews.record_feedback(actor, target, body))
        return await self._view(actor, session)

    async def sign_revision(self, actor: Actor, sid: str, body: SignInput) -> SessionView:
        sid = _id(sid, "sid")
        target = _target(sid, body.version, body.retry_key)
        session = await self._run(lambda: self.reviews.sign(actor, target, body))
        return await self._view(actor, session)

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
        sid = _id(sid, "sid")
        return await self._run(
            lambda: self.reviews.read_feedback(
                actor, sid, scope=scope, cursor=cursor, limit=limit, item_id=item_id
            )
        )

    async def read_history(self, actor: Actor, sid: str, cursor: int, limit: int) -> HistoryPage:
        sid = _id(sid, "sid")
        return await self._run(lambda: self.reviews.history(actor, sid, cursor, limit))

    async def get_revision(self, actor: Actor, sid: str, number: int) -> Revision:
        sid = _id(sid, "sid")
        session = await self._run(lambda: self.use_cases.get(actor, sid))
        found = next((r for r in session.revisions if r.number == number), None)
        if found is None:
            raise ProblemError(404, f"Unknown revision {number}.")
        return found

    async def get_record(
        self, actor: Actor, sid: str, record_id: Identifier, revision: int | None
    ) -> RecordView:
        sid = _id(sid, "sid")
        record_id = _id(record_id, "record_id")
        return await self._run(lambda: self.reviews.get_record(actor, sid, record_id, revision))

    async def read_impacts(
        self, actor: Actor, sid: str, revision: int | None, status: Status | None
    ) -> Impacts:
        sid = _id(sid, "sid")
        return await self._run(lambda: self.reviews.impacts(actor, sid, revision, status))

    async def read_readiness(self, actor: Actor, sid: str, revision: int | None) -> Readiness:
        sid = _id(sid, "sid")
        return await self._run(lambda: self.reviews.readiness(actor, sid, revision))

    async def search_items(
        self, actor: Actor, sid: str, query: ItemQuery, cursor: int, limit: int
    ) -> ItemPage:
        sid = _id(sid, "sid")
        return await self._run(lambda: self.reviews.search_items(actor, sid, query, cursor, limit))

    async def list_recoveries(self, actor: Actor, sid: str) -> Recoveries:
        sid = _id(sid, "sid")
        found = await self._run(lambda: self.use_cases.recoveries(actor, sid))
        return Recoveries(recoveries=found)

    async def dismiss_recovery(self, actor: Actor, sid: str, recovery_id: str) -> None:
        sid, recovery_id = _id(sid, "sid"), _id(recovery_id, "recovery_id")
        await self._run(lambda: self.use_cases.dismiss_recovery(actor, sid, recovery_id))

    async def export_handover(
        self, actor: Actor, sid: str, fmt: Literal["html", "json"], revision: int | None
    ) -> ExportFile:
        sid = _id(sid, "sid")
        snapshot = await self._run(lambda: self.reviews.handover(actor, sid, revision))
        number = snapshot["revision"]
        text = render_html(snapshot) if fmt == "html" else _json(snapshot)
        return ExportFile(
            format=fmt,
            media_type=MEDIA[fmt],
            filename=f"review-{_SAFE_NAME.sub('_', sid)}-r{number}.{fmt}",
            text=text,
        )

    async def export_package(self, actor: Actor, sid: str) -> Package:
        sid = _id(sid, "sid")
        data = await self._run(lambda: self.use_cases.export_package(actor, sid))
        return Package.model_validate(data)  # what exports here is the documented shape

    async def import_package(self, actor: Actor, body: ImportInput) -> SessionView:
        session = await self._run(
            lambda: self.use_cases.import_package(actor, body.package.as_sent(), body.retry_key)
        )
        return await self._view(actor, session)


def _json(snapshot: Data) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2)
