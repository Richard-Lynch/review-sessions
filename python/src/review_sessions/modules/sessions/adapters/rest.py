"""REST interface: ``main.py`` serves these routes under ``/api/<module name>``, here ``/v1``.

Each route shares its function name with an MCP tool (``tests/test_app.py`` checks the pairing).
Every route needs ``Authorization: Bearer <token>``; the token alone names the caller. Bodies
forbid unknown fields, so a body cannot claim to be someone else, and no other header is read.
Refusals are ``{"detail", "recovery"}``. Each route documents the statuses it can refuse with:
``READ`` for reads and ``WRITE`` for writes, below, and the OpenAPI document shows them per
route; every one has its own next step in ``problem.RECOVERY``.
"""

from collections.abc import Callable, Coroutine
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field

from review_sessions.modules.sessions.adapters.gateway import (
    MEDIA,
    ActionInput,
    ChangeInput,
    CreateInput,
    Gateway,
    ImportInput,
    Recoveries,
    example_view,
)
from review_sessions.modules.sessions.application.decisions import (
    SessionView,
)
from review_sessions.modules.sessions.application.service import MAX_CURSOR, Package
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
    MAX_PAGE,
    FeedbackInput,
    FeedbackPage,
    Scope,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import MAX_COUNT, Actor, Page, Revision
from review_sessions.problem import responses

PREFIX = "/v1"

_bearer = HTTPBearer(auto_error=False, description="A token this server issued.")

Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
Cursor = Annotated[
    int,
    Query(ge=0, le=MAX_CURSOR, description="Resume after this point (0: from the start)."),
]
Limit = Annotated[int, Query(ge=1, le=MAX_PAGE)]
OptionalRevision = Annotated[int | None, Query(ge=1, le=MAX_COUNT)]
RevisionNumber = Annotated[int, PathParam(ge=1, le=MAX_COUNT)]

READ = responses(401, 403, 404, 422)
WRITE = responses(400, 401, 403, 404, 409, 413, 422)
# A route that answers with the session view shows a working example of it.
_VIEW = {200: {"content": {"application/json": {"example": example_view()}}}}
VIEW_READ = READ | _VIEW
VIEW_WRITE = WRITE | _VIEW


class ItemSearch(ItemQuery):
    """The item filters plus the page, as one set of query parameters (no others accepted)."""

    cursor: int = Field(
        default=0, ge=0, le=MAX_CURSOR, description="Resume after this point (0: from the start)."
    )
    limit: int = Field(default=50, ge=1, le=MAX_PAGE)


def build_router(gateway: Gateway) -> APIRouter:  # ruff: ignore[complex-structure] a closure per route
    """Create the routes, delegating every call to ``gateway`` (over the use-case port)."""

    class AuthenticatedRoute(APIRoute):
        """Identify the caller before the body is parsed or validated.

        No token, or an unknown one, is the 401 problem even when the body is invalid: nothing a
        stranger sends is read, and no validation detail reaches them.
        """

        def get_route_handler(self) -> Callable[[Request], Coroutine[None, None, Response]]:
            handle = super().get_route_handler()

            async def authenticated(request: Request) -> Response:
                gateway.actor(request.headers.getlist("authorization"))
                return await handle(request)

            return authenticated

    router = APIRouter(prefix=PREFIX, route_class=AuthenticatedRoute)

    def caller(credentials: HTTPAuthorizationCredentials | None) -> Actor:
        # Only one header reaches here: the route refused a request with more.
        return gateway.actor(
            [f"{credentials.scheme} {credentials.credentials}"] if credentials else []
        )

    @router.get("", responses=READ)
    async def list_sessions(bearer: Bearer, cursor: Cursor = 0, limit: Limit = 50) -> Page:
        """The sessions you are a member of, ordered by ID; ``next_cursor`` is null at the end."""
        return await gateway.list_sessions(caller(bearer), cursor, limit)

    @router.post("", responses=VIEW_WRITE)
    async def create_session(bearer: Bearer, body: CreateInput) -> SessionView:
        """A new draft you own. The same retry key and content return the same session."""
        return await gateway.create_session(caller(bearer), body)

    @router.post("/import", responses=VIEW_WRITE)
    async def import_package(bearer: Bearer, body: ImportInput) -> SessionView:
        """A workspace package (schema_version 3) as a new session you own; it grants nothing."""
        return await gateway.import_package(caller(bearer), body)

    @router.get("/{sid}", responses=VIEW_READ)
    async def get_session(bearer: Bearer, sid: str) -> SessionView:
        """The full session view: content, your role, shared feedback and your own notes."""
        return await gateway.get_session(caller(bearer), sid)

    @router.post("/{sid}/feedback", responses=VIEW_WRITE)
    async def record_feedback(bearer: Bearer, sid: str, body: FeedbackInput) -> SessionView:
        """Answer, comment (both in one write), or edit, archive or share your own comment."""
        return await gateway.record_feedback(caller(bearer), sid, body)

    @router.get("/{sid}/feedback", responses=READ)
    async def read_feedback(
        bearer: Bearer,
        sid: str,
        scope: Scope = "shared",
        cursor: Cursor = 0,
        limit: Limit = 50,
        item_id: str | None = None,
    ) -> FeedbackPage:
        """Feedback events after ``cursor`` (a ``seq``); ``private`` reads only your own notes.

        ``next_cursor`` is null on the last page: to resume later, pass the last event's ``seq``.
        """
        return await gateway.read_feedback(
            caller(bearer), sid, scope=scope, cursor=cursor, limit=limit, item_id=item_id
        )

    @router.post("/{sid}/sign", responses=VIEW_WRITE)
    async def sign_revision(bearer: Bearer, sid: str, body: SignInput) -> SessionView:
        """Sign the latest published revision; each blocker needs an owned exception."""
        return await gateway.sign_revision(caller(bearer), sid, body)

    @router.post("/{sid}/change", responses=VIEW_WRITE)
    async def change_session(bearer: Bearer, sid: str, body: ChangeInput) -> SessionView:
        """Apply one command at ``version``: ``{"action": ..., "data": {...}}``.

        The command's fields always nest under ``data``, for example
        ``{"action": "member", "data": {"id": "cleo.reviewer", "role": "reviewer"}}`` or
        ``{"action": "add_item", "data": {"id": "I1", "kind": "issue", ...}}``. Actions cover
        the lifecycle, content, membership and items.
        """
        return await gateway.change_session(caller(bearer), sid, body)

    @router.get(
        "/{sid}/export",
        responses={
            **READ,
            200: {"content": {MEDIA["html"]: {}, MEDIA["json"]: {}}, "description": "The file"},
        },
        response_class=Response,
    )
    async def export_handover(
        bearer: Bearer,
        sid: str,
        fmt: Annotated[Literal["html", "json"], Query(alias="format")] = "json",
        revision: OptionalRevision = None,
    ) -> Response:
        """The read-only handover of one published revision, as offline HTML or JSON."""
        file = await gateway.export_handover(caller(bearer), sid, fmt, revision)
        headers = {
            "Content-Disposition": f'attachment; filename="{file.filename}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        }
        return Response(file.text, media_type=file.media_type, headers=headers)

    @router.get("/{sid}/package", responses=READ)
    async def export_package(bearer: Bearer, sid: str) -> Package:
        """The portable workspace package (schema_version 3): shared feedback only, no notes."""
        return await gateway.export_package(caller(bearer), sid)

    @router.get("/{sid}/history", responses=READ)
    async def read_history(
        bearer: Bearer, sid: str, cursor: Cursor = 0, limit: Limit = 50
    ) -> HistoryPage:
        """The audit history from offset ``cursor``, oldest first.

        ``next_cursor`` is null on the last page: to resume later, pass ``cursor`` plus the
        number of events read.
        """
        return await gateway.read_history(caller(bearer), sid, cursor, limit)

    @router.get("/{sid}/revisions/{number}", responses=READ)
    async def get_revision(bearer: Bearer, sid: str, number: RevisionNumber) -> Revision:
        """One published revision's exact content."""
        return await gateway.get_revision(caller(bearer), sid, number)

    @router.get("/{sid}/records/{record_id}", responses=READ)
    async def get_record(
        bearer: Bearer, sid: str, record_id: str, revision: OptionalRevision = None
    ) -> RecordView:
        """One card, reference or item: from a revision, or the draft when none is given."""
        return await gateway.get_record(caller(bearer), sid, record_id, revision)

    @router.get("/{sid}/impacts", responses=READ)
    async def read_impacts(
        bearer: Bearer, sid: str, revision: OptionalRevision = None, status: Status | None = None
    ) -> Impacts:
        """Which decisions still fit a revision and why not; counts cover every status."""
        return await gateway.read_impacts(caller(bearer), sid, revision, status)

    @router.get("/{sid}/items", responses=READ)
    async def search_items(
        bearer: Bearer,
        sid: str,
        search: Annotated[ItemSearch, Query()],
    ) -> ItemPage:
        """Backlog items matching every given filter, in record order, one page at a time.

        Filter by ``kind``, ``label``, ``milestone``, ``status`` or ``text`` (key, title or body,
        any case). ``archived`` false (the default) leaves archived items out. ``revision``
        searches a published revision instead of the draft. Resume with ``next_cursor``.
        """
        query = ItemQuery.model_validate(search.model_dump(exclude={"cursor", "limit"}))
        return await gateway.search_items(caller(bearer), sid, query, search.cursor, search.limit)

    @router.get("/{sid}/readiness", responses=READ)
    async def read_readiness(
        bearer: Bearer, sid: str, revision: OptionalRevision = None
    ) -> Readiness:
        """What still blocks sign-off of a revision (default: the latest)."""
        return await gateway.read_readiness(caller(bearer), sid, revision)

    @router.get("/{sid}/recoveries", responses=READ)
    async def list_recoveries(bearer: Bearer, sid: str) -> Recoveries:
        """Your own changes that lost a version race, kept so you can re-apply them."""
        return await gateway.list_recoveries(caller(bearer), sid)

    @router.delete("/{sid}/recoveries/{recovery_id}", status_code=204, responses=READ)
    async def dismiss_recovery(bearer: Bearer, sid: str, recovery_id: str) -> None:
        """Drop one of your own kept changes, once it is re-applied or no longer wanted."""
        await gateway.dismiss_recovery(caller(bearer), sid, recovery_id)

    @router.post("/{sid}/{action}", responses=VIEW_WRITE)
    async def apply_action(bearer: Bearer, sid: str, action: str, body: ActionInput) -> SessionView:
        """A lifecycle action such as publish, revise, archive or reopen, at ``version``."""
        return await gateway.apply_action(caller(bearer), sid, action, body)

    return router
