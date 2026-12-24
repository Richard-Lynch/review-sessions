"""One documented error shape for every interface: ``{"detail": ..., "recovery": ...}``.

Adapters raise ``ProblemError``; ``main.py`` renders it for REST, and the MCP adapters turn it
into a tool error naming the same next step.
"""

import re
import secrets
import traceback
from collections.abc import Mapping, Sequence

import mcp_types as mt
import structlog
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastmcp.exceptions import ToolError
from fastmcp.exceptions import ValidationError as ArgumentsRefused
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import ToolResult
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

UNAUTHORIZED = 401
NOT_FOUND = 404
INTERNAL = 500
INTERNAL_DETAIL = (
    "The server could not complete the request; nothing about the failure is shown here."
)


RECOVERY = {
    400: "Send the body as well-formed UTF-8 JSON, as the OpenAPI document shows it.",
    401: "Send Authorization: Bearer <token> with a token this server issued.",
    403: "Ask the session owner for access or a role that allows this.",
    404: "Check the ID; list what exists, then retry with a known one.",
    # The stale-version step, the commonest 409 and the one OpenAPI shows; each other kind of
    # conflict sends its own (the sessions gateway's CONFLICT_RECOVERY).
    409: (
        "Reload the session and re-apply your change on the latest version under the same"
        " retry key, which settles its kept copy."
    ),
    405: "Use a method this route accepts; the OpenAPI document lists them.",
    413: (
        "Send a smaller body: a package is counted in bytes of compact UTF-8 JSON, as the"
        " server exports it, within the package bound the detail names."
    ),
    422: "Fix the request as the detail says, then send it again.",
    500: (
        "Retry later with the same retry key; if it keeps failing, give the server's operator"
        " the error id."
    ),
}


# For a status with no entry of its own: neutral, never another status's advice.
UNLISTED_RECOVERY = "Check the request against the OpenAPI document, then send it again."


class ProblemBody(BaseModel):
    """What a refused request returns."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    detail: str
    recovery: str


class ProblemError(Exception):
    """A refusal with an HTTP status, a reason and the next safe step."""

    def __init__(self, status: int, detail: str, recovery: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.body = ProblemBody(detail=detail, recovery=recovery or RECOVERY.get(status, ""))

    def __str__(self) -> str:
        return f"{self.body.detail} Next: {self.body.recovery}"


async def problem_response(_request: Request, exc: Exception) -> JSONResponse:
    """The REST rendering of a ``ProblemError``."""
    if not isinstance(exc, ProblemError):
        raise exc
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == UNAUTHORIZED else None
    return JSONResponse(exc.body.model_dump(), status_code=exc.status, headers=headers)


UNPROCESSABLE = 422
MAX_REPORTED = 5


_PLAIN_PART = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TAG_ERRORS = frozenset({"union_tag_invalid", "union_tag_not_found"})


def validation_text(error: Mapping[str, object]) -> str:
    """One validation error as ``loc: why``, never echoing what the caller sent.

    A location part that is not a short plain name (an unknown key the caller chose) is shown
    as ``<field>``, and a wrong union tag names the expected tags, not the one sent.
    """
    loc = error.get("loc", ())
    parts = loc if isinstance(loc, tuple | list) else ()
    where = ".".join(
        str(p) if isinstance(p, int) or _PLAIN_PART.fullmatch(str(p)) else "<field>" for p in parts
    )
    why = str(error.get("msg", "invalid"))
    if error.get("type") in _TAG_ERRORS:
        context = error.get("ctx")
        expected = context.get("expected_tags", "") if isinstance(context, dict) else ""
        why = f"unknown kind; expected one of {expected}" if expected else "a kind is required"
    return f"{where or 'body'}: {why}"


def invalid_request(errors: Sequence[Mapping[str, object]]) -> ProblemError:
    """The 422 for input refused before any use case ran: each field and why, never a value."""
    parts = [validation_text(error) for error in errors[:MAX_REPORTED]]
    more = len(errors) - MAX_REPORTED
    detail = "; ".join(parts) + (f"; and {more} more" if more > 0 else "")
    return ProblemError(
        UNPROCESSABLE, f"Invalid request: {detail or 'it does not fit the schema'}."
    )


async def validation_response(_request: Request, exc: Exception) -> JSONResponse:
    """A request the framework refused before any route ran, in the same problem shape.

    Names each failing field and why, never the value sent (it may hold a secret or be huge).
    """
    if not isinstance(exc, RequestValidationError):
        raise exc
    problem = invalid_request(list(exc.errors()))
    return JSONResponse(problem.body.model_dump(), status_code=UNPROCESSABLE)


class SchemaRefusals(Middleware):
    """MCP arguments that fail a tool's schema, refused as REST refuses them.

    FastMCP validates arguments before the tool runs, and pydantic's own text echoes the
    value sent and names no next step. Every use-case failure inside a tool is already a
    problem (or the generic one), so a ValidationError reaching here is the arguments'.
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        failure: ToolError
        try:
            return await call_next(context)
        except ArgumentsRefused as error:  # fastmcp's, caused by pydantic's
            cause = error.__cause__
            errors = cause.errors() if isinstance(cause, ValidationError) else []
            failure = ToolError(str(invalid_request(errors)))
        raise failure  # after the except block: no chain back to the value sent


def several_authorizations(count: int) -> str:
    """The 401 detail for a request with more than one Authorization header: none is chosen."""
    return f"{count} Authorization headers were sent, so the request has no actor."


# A working example body for each documented refusal (OpenAPI only).
EXAMPLE_DETAIL = {
    400: "There was an error parsing the body",
    401: "No valid bearer token was sent, so the request has no actor.",
    403: "Readers cannot respond; ask the owner for the reviewer role.",
    404: "Unknown item Q9 in revision 1.",
    409: "Version conflict: your change was kept for recovery. Refresh and re-apply it.",
    413: (
        "Request body too large: this server accepts at most 33,000,000 bytes, a package of at"
        " most 32,000,000 bytes of compact UTF-8 JSON."
    ),
    422: "body.retry_key: Field required",
    500: f"{INTERNAL_DETAIL} Error id: 0123456789abcdef.",
}


def responses(*statuses: int) -> dict[int | str, dict[str, object]]:
    """OpenAPI ``responses``: the refusals a route documents, and the generic 500 of any."""
    return {
        s: {
            "model": ProblemBody,
            "description": RECOVERY[s],
            "content": {
                "application/json": {
                    "example": {"detail": EXAMPLE_DETAIL[s], "recovery": RECOVERY[s]}
                }
            },
        }
        for s in (*statuses, INTERNAL)
    }


def failure_summary(error: BaseException) -> dict[str, str | list[str]]:
    """What the server log keeps of an unexpected failure: enough to find it, nothing private.

    The exception's type and where it was raised (file, line and function of each frame), plus
    a failing SQL statement's text without its parameters. Never the message, the arguments or
    any frame's locals: those can hold a bearer token, a private note or a stored row.
    """
    frames = [
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    ]
    summary: dict[str, str | list[str]] = {
        "error_type": f"{type(error).__module__}.{type(error).__qualname__}",
        "frames": frames,
    }
    statement = getattr(error, "statement", None)
    if isinstance(statement, str):
        summary["statement"] = statement
    cause = error.__cause__ or error.__context__
    if cause is not None:
        summary["cause_type"] = f"{type(cause).__module__}.{type(cause).__qualname__}"
    return summary


async def internal_response(request: Request, error: Exception) -> JSONResponse:
    """An unexpected REST failure: a sanitised summary is logged; the client gets the generic one.

    No storage or driver text, statement or parameter reaches the response. The log names the
    matched route (``route_name``), never the path sent.
    """
    problem = unexpected(
        error, interface="rest", operation=f"{request.method} {route_name(request)}"
    )
    return JSONResponse(status_code=INTERNAL, content=problem.body.model_dump())


def route_name(request: Request) -> str:
    """The matched route as code names it, or a constant when no route matched.

    Its endpoint's qualified name and its path template within its router: both fixed by the
    code, never by the path sent, which holds the caller's IDs and free-form segments.
    """
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    endpoint = getattr(route, "endpoint", None)
    if not isinstance(template, str) or endpoint is None:
        return "(no matched route)"
    # An ASGI app instance (the MCP route's) has no __qualname__ of its own: name its class.
    named = endpoint if hasattr(endpoint, "__qualname__") else type(endpoint)
    return f"{named.__module__}.{named.__qualname__} {template}"


def _log() -> structlog.stdlib.BoundLogger:
    """The configured structured logger, looked up per failure (rare), never cached at import."""
    return structlog.get_logger(__name__)


def internal_problem(error_id: str) -> ProblemError:
    """The generic problem for an unexpected failure: the same text on every interface.

    It carries only the failure's opaque error id, which is also on its server log line, so an
    operator can match a client's report to the log.
    """
    return ProblemError(INTERNAL, f"{INTERNAL_DETAIL} Error id: {error_id}.")


def unexpected(error: Exception, *, interface: str, operation: str) -> ProblemError:
    """Log a sanitised summary of an unexpected failure and return the generic problem for it."""
    error_id = secrets.token_hex(8)
    _log().error(
        "unexpected_error",
        error_id=error_id,
        interface=interface,
        operation=operation,
        **failure_summary(error),
    )
    return internal_problem(error_id)


async def http_problem_response(_request: Request, error: Exception) -> JSONResponse:
    """A framework refusal (no such route, method not allowed) in the documented problem shape."""
    if not isinstance(error, StarletteHTTPException):
        raise error
    status = error.status_code
    detail = error.detail if isinstance(error.detail, str) else "Request refused."
    body = ProblemBody(detail=detail, recovery=RECOVERY.get(status, UNLISTED_RECOVERY))
    return JSONResponse(status_code=status, content=body.model_dump(), headers=error.headers)
