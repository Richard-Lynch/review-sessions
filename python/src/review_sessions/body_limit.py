"""One request-body bound for REST and MCP alike, counted as the body streams in.

The largest body a client needs to send is a package: the sessions module accepts and exports
one of up to ``MAX_PACKAGE_BYTES`` bytes of compact UTF-8 JSON (as the server exports it, and
as the sessions module measures it), and an import wraps it in a
small envelope (a retry key, or MCP's JSON-RPC call). So the bound for a caller with a valid
bearer token is the package bound plus ``ENVELOPE_BYTES``; a request without one may send at
most ``ANONYMOUS_BYTES``, since it is refused anyway and must not make the server hold more.

Nothing is buffered here. A declared ``Content-Length`` past the bound is refused before a byte
is read (unless ``Transfer-Encoding`` is also sent, when the length means nothing); every body
is also counted as the app reads it, and the moment it passes the bound the app sees the client
gone and the caller gets the refusal instead of whatever the app would have sent. A refusal
names the bound and the next step: a problem body on REST, a JSON-RPC error on MCP.

A request with more than one ``Authorization`` header is refused here, unread, on every path
(the rule is one header, not one identity), and so is one whose headers cannot be read.
"""

import hmac
import json
from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Final

from review_sessions.problem import RECOVERY, ProblemBody, several_authorizations

# The unit the sessions module measures a package in (its PACKAGE_UNIT; a test holds them equal).
PACKAGE_UNIT: Final = "bytes of compact UTF-8 JSON"

type Scope = MutableMapping[str, object]
type Message = MutableMapping[str, object]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]
type ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

TOO_LARGE: Final = 413
UNAUTHORIZED: Final = 401
ENVELOPE_BYTES: Final = 1_000_000
ANONYMOUS_BYTES: Final = 65_536
JSON_RPC_INVALID_REQUEST: Final = -32600
BEARER: Final = "bearer"
UNREADABLE: Final = "The request's headers could not be read, so the request has no actor."


def too_large_detail(limit: int, package_bytes: int) -> str:
    return (
        f"Request body too large: this server accepts at most {limit:,} bytes, a package of at"
        f" most {package_bytes:,} {PACKAGE_UNIT}."
    )


def anonymous_detail() -> str:
    return (
        "No valid bearer token was sent, so the request has no actor: a body over"
        f" {ANONYMOUS_BYTES:,} bytes is refused unread."
    )


class BodyLimit:
    """ASGI middleware: refuse any HTTP request whose body passes its caller's bound."""

    def __init__(
        self, app: ASGIApp, *, package_bytes: int, mcp_path: str, tokens: Iterable[str]
    ) -> None:
        self.app = app
        self.package_bytes = package_bytes
        self.limit = package_bytes + ENVELOPE_BYTES
        self.mcp_path = mcp_path
        self._tokens = tuple(token.encode() for token in tokens)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        pairs = _pairs(scope)
        sent = _headers(pairs, b"authorization") if pairs is not None else []
        if pairs is None or len(sent) > 1:  # none is chosen, and nothing is read
            detail = UNREADABLE if pairs is None else several_authorizations(len(sent))
            await self._refuse(scope, send, UNAUTHORIZED, detail, RECOVERY[UNAUTHORIZED])
            return
        trusted = self._authenticated(sent)
        allowed = self.limit if trusted else ANONYMOUS_BYTES

        async def refuse() -> None:
            if trusted:
                detail = too_large_detail(self.limit, self.package_bytes)
                await self._refuse(scope, send, TOO_LARGE, detail, RECOVERY[TOO_LARGE])
            else:
                await self._refuse(
                    scope, send, UNAUTHORIZED, anonymous_detail(), RECOVERY[UNAUTHORIZED]
                )

        declared = _content_length(pairs)
        if declared is not None and declared > allowed:
            await refuse()
            return
        stream = _Stream(receive, send, allowed, refuse)
        await self.app(scope, stream.receive, stream.send)
        await stream.finish()

    def _authenticated(self, sent: list[bytes]) -> bool:
        """Whether the one ``Authorization`` value sent is this server's token (constant time)."""
        value = sent[0] if len(sent) == 1 else None
        scheme, _, token = (value or b"").decode("latin-1").strip().partition(" ")
        if scheme.lower() != BEARER or not token.strip():
            return False
        candidate = token.strip().encode("latin-1")
        found = False
        for known in self._tokens:
            found = hmac.compare_digest(known, candidate) or found
        return found

    async def _refuse(
        self, scope: Scope, send: Send, status: int, detail: str, recovery: str
    ) -> None:
        if scope.get("path") == self.mcp_path:
            error = {"code": JSON_RPC_INVALID_REQUEST, "message": f"{detail} Next: {recovery}"}
            payload: object = {"jsonrpc": "2.0", "id": None, "error": error}
        else:
            payload = ProblemBody(detail=detail, recovery=recovery).model_dump()
        content = json.dumps(payload).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(content)).encode()),
            (b"connection", b"close"),
        ]
        if status == UNAUTHORIZED:
            headers.append((b"www-authenticate", b"Bearer"))  # as the routes' own 401 says it
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": content})


class _Stream:
    """One request's body, counted as the app reads it; past the bound, the refusal answers."""

    def __init__(
        self, receive: Receive, send: Send, allowed: int, refuse: Callable[[], Awaitable[None]]
    ) -> None:
        self._receive, self._send, self._allowed, self._refuse = receive, send, allowed, refuse
        self.size = 0
        self.over = self.started = self.refused = False

    async def receive(self) -> Message:
        if self.over:
            return {"type": "http.disconnect"}
        message = await self._receive()
        if message.get("type") == "http.request":
            body = message.get("body", b"")
            self.size += len(body) if isinstance(body, bytes) else 0
            if self.size > self._allowed:
                self.over = True
                return {"type": "http.disconnect"}  # the app stops reading here
        return message

    async def send(self, message: Message) -> None:
        if self.over and not self.started:
            await self.finish()
            return  # what the app answers to a vanished client never reaches the caller
        if message.get("type") == "http.response.start":
            self.started = True
        await self._send(message)

    async def finish(self) -> None:
        if self.over and not self.started and not self.refused:
            self.refused = True
            await self._refuse()


type Headers = list[tuple[bytes, bytes]]


def _pairs(scope: Scope) -> Headers | None:
    """Every header pair the scope carries, names lowercased, whatever sequence holds them.

    ``None`` when they cannot be read (not a list or tuple of byte pairs): such a request is
    refused, never taken to carry no ``Authorization`` header.
    """
    headers = scope.get("headers", ())
    if not isinstance(headers, (list, tuple)):
        return None
    pairs: Headers = []
    for pair in headers:
        match pair:
            case (bytes() as key, bytes() as value):
                pairs.append((key.lower(), value))
            case _:
                return None
    return pairs


def _headers(pairs: Headers, name: bytes) -> list[bytes]:
    """Every value of the header ``name``."""
    return [value for key, value in pairs if key == name]


def _header(pairs: Headers, name: bytes) -> bytes | None:
    found = _headers(pairs, name)
    return found[0] if found else None


def _content_length(pairs: Headers) -> int | None:
    """The declared length, or None when it is absent, malformed or overridden by chunking."""
    if _header(pairs, b"transfer-encoding") is not None:
        return None
    value = _header(pairs, b"content-length")
    return int(value) if value is not None and value.isdigit() else None
