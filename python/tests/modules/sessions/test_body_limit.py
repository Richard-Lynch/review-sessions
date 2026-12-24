"""One request-body bound for REST and MCP: the package bound plus a small envelope.

Unit tests drive BodyLimit over a recording app, with and without a declared length. The app
tests send real requests: a package over the MCP SDK's 4 MiB default imports over both
interfaces; a package just over the package bound reaches the service's own refusal on each;
a body just over the request bound is refused before the app reads it, with the bound named.
"""

import json
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from structlog.testing import capture_logs

from review_sessions import body_limit, main
from review_sessions.body_limit import (
    ANONYMOUS_BYTES,
    ENVELOPE_BYTES,
    BodyLimit,
    Message,
    Receive,
    Scope,
    Send,
    anonymous_detail,
    too_large_detail,
)
from review_sessions.main import MCP_PATH
from review_sessions.modules.sessions.application import service
from review_sessions.modules.sessions.application.service import MAX_PACKAGE_BYTES
from review_sessions.problem import EXAMPLE_DETAIL, RECOVERY, several_authorizations
from tests.conftest import authorization
from tests.modules.sessions.conftest import OWNER, REVIEWER, TOKEN, guide

API = "/api/sessions/v1"
ADA = {"Authorization": authorization(TOKEN[OWNER.id])}
MCP_HEADERS = ADA | {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
SMALL = 100  # a package bound for the unit tests; the request bound adds ENVELOPE_BYTES


class Recorder:
    """An ASGI app that reads its whole body and answers 200."""

    def __init__(self) -> None:
        self.body: bytes | None = None

    async def __call__(self, _scope: Scope, receive: Receive, send: Send) -> None:
        chunks = b""
        while True:
            message = await receive()
            body = message.get("body", b"")
            chunks += body if isinstance(body, bytes) else b""
            if not message.get("more_body", False):
                break
        self.body = chunks
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


TOKEN_TEXT = TOKEN[OWNER.id]  # any configured token


async def call(
    size: int,
    *,
    declared: bool,
    path: str = "/api/x",
    token: bool = True,
    claimed: int | None = None,
) -> tuple[Recorder, list[Message]]:
    """``size`` bytes in two chunks; ``claimed`` sends that length beside chunked encoding."""
    app = Recorder()
    limited = BodyLimit(app, package_bytes=SMALL, mcp_path=MCP_PATH, tokens=[TOKEN_TEXT])
    body = b"x" * size
    headers = [(b"content-length", str(size).encode())] if declared else []
    if claimed is not None:
        headers = [(b"content-length", str(claimed).encode()), (b"transfer-encoding", b"chunked")]
    if token:
        headers.append((b"authorization", f"Bearer {TOKEN_TEXT}".encode()))
    halves = [body[: size // 2], body[size // 2 :]]
    incoming: list[Message] = [
        {"type": "http.request", "body": halves[0], "more_body": True},
        {"type": "http.request", "body": halves[1], "more_body": False},
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return incoming.pop(0)

    async def send(message: Message) -> None:
        sent.append(message)

    await limited({"type": "http", "path": path, "headers": headers}, receive, send)
    return app, sent


def answer(sent: list[Message]) -> tuple[object, dict[str, object]]:
    body = sent[1]["body"]
    assert isinstance(body, bytes)
    parsed = json.loads(body)
    assert isinstance(parsed, dict)
    return sent[0]["status"], parsed


LIMIT = SMALL + ENVELOPE_BYTES


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_a_body_at_the_bound_reaches_the_app_whole(declared: bool) -> None:
    app, sent = await call(LIMIT, declared=declared)
    assert app.body == b"x" * LIMIT
    assert sent[0]["status"] == 200


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_a_body_past_the_bound_is_refused_unread_with_the_bound_named(
    declared: bool,
) -> None:
    app, sent = await call(LIMIT + 1, declared=declared)
    assert app.body is None if declared else len(app.body or b"") <= LIMIT
    status, body = answer(sent)
    assert status == 413
    assert body == {"detail": too_large_detail(LIMIT, SMALL), "recovery": RECOVERY[413]}
    assert f"at most {LIMIT:,} bytes, a package of at most {SMALL:,}" in str(body["detail"])


@pytest.mark.anyio
async def test_over_mcp_the_refusal_is_a_json_rpc_error() -> None:
    _, sent = await call(LIMIT + 1, declared=True, path=MCP_PATH)
    status, body = answer(sent)
    assert status == 413
    error = body["error"]
    assert isinstance(error, dict)
    assert (body["jsonrpc"], body["id"], error["code"]) == ("2.0", None, -32600)
    assert error["message"] == f"{too_large_detail(LIMIT, SMALL)} Next: {RECOVERY[413]}"


def package_over_four_mib(client: TestClient) -> dict[str, object]:
    """A real exported package past the MCP SDK's 4 MiB default (each version is kept)."""
    created = client.post(
        API,
        json={"content": guide().model_dump(mode="json"), "retry_key": "big-0"},
        headers=ADA,
    )
    assert created.status_code == 200, created.text[:300]
    sid, version = created.json()["id"], created.json()["version"]
    steps: list[dict[str, object]] = [
        {
            "action": "add_item",
            "data": {"id": f"T{n}", "kind": "task", "title": "Stop", "body": "x" * 199_000},
        }
        for n in range(5)
    ]
    for n, command in enumerate(steps):
        body = {"version": version, "retry_key": f"big-{n + 1}", "command": command}
        version = client.post(f"{API}/{sid}/change", json=body, headers=ADA).json()["version"]
    publish = {"version": version, "retry_key": "big-publish", "data": {}}
    assert client.post(f"{API}/{sid}/publish", json=publish, headers=ADA).status_code == 200
    package = client.get(f"{API}/{sid}/package", headers=ADA).json()
    assert isinstance(package, dict)
    assert 4 * 2**20 < len(json.dumps(package)) < MAX_PACKAGE_BYTES
    return package


def mcp_call(client: TestClient, tool: str, arguments: dict[str, object]) -> dict[str, object]:
    raw = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    reply = client.post(MCP_PATH, content=json.dumps(raw).encode(), headers=MCP_HEADERS)
    assert reply.status_code == 200, reply.text[:300]
    body = reply.json()
    assert isinstance(body, dict)
    result = body["result"]
    assert isinstance(result, dict)
    return result


def test_a_package_over_four_mib_imports_over_rest_and_mcp(client: TestClient) -> None:
    package = package_over_four_mib(client)
    rest = client.post(
        f"{API}/import",
        json={"package": package | {"id": "copy-rest"}, "retry_key": "r"},
        headers=ADA,
    )
    assert rest.status_code == 200
    result = mcp_call(
        client,
        "sessions_import_package",
        {"package": package | {"id": "copy-mcp"}, "retry_key": "m"},
    )
    assert "isError" not in result or result["isError"] is False
    imported = result["structuredContent"]
    assert isinstance(imported, dict)
    assert imported["content"] == rest.json()["content"]


def oversized_package() -> dict[str, object]:
    """Just past the package bound, and well inside the request bound."""
    return {"schema_version": 3, "pad": "x" * MAX_PACKAGE_BYTES}


def test_a_package_past_its_bound_gets_the_service_refusal_on_both(client: TestClient) -> None:
    body: dict[str, object] = {"package": oversized_package(), "retry_key": "huge"}
    rest = client.post(f"{API}/import", json=body, headers=ADA)
    assert rest.status_code == 422
    assert "Package too large" in rest.json()["detail"]
    result = mcp_call(client, "sessions_import_package", body)
    assert result["isError"] is True
    assert "Package too large" in json.dumps(result["content"])


@pytest.mark.parametrize("path", [f"{API}/import", MCP_PATH])
def test_a_body_past_the_request_bound_is_refused_before_the_app(
    client: TestClient, path: str
) -> None:
    limit = MAX_PACKAGE_BYTES + ENVELOPE_BYTES
    reply = client.post(path, content=b" " * (limit + 1), headers=MCP_HEADERS)
    assert reply.status_code == 413
    assert f"at most {limit:,} bytes" in reply.text


def test_the_app_uses_the_package_bound_from_the_sessions_module() -> None:
    assert main.MAX_PACKAGE_BYTES == MAX_PACKAGE_BYTES


def test_the_documented_413_is_what_an_oversized_write_gets(client: TestClient) -> None:
    """Every write route documents the refusal word for word as the server sends it."""
    limit = MAX_PACKAGE_BYTES + ENVELOPE_BYTES
    assert EXAMPLE_DETAIL[413] == too_large_detail(limit, MAX_PACKAGE_BYTES)
    spec = client.get("/openapi.json").json()
    documented = spec["paths"][f"{API}/import"]["post"]["responses"]["413"]
    example = documented["content"]["application/json"]["example"]
    sent = client.post(f"{API}/import", content=b" " * (limit + 1), headers=ADA)
    assert (sent.status_code, sent.json()) == (413, example)


@pytest.mark.anyio
async def test_a_short_declared_length_beside_chunking_does_not_lift_the_bound() -> None:
    app, sent = await call(LIMIT + 1, declared=False, claimed=10)
    assert len(app.body or b"") <= LIMIT
    status, body = answer(sent)
    assert (status, body["recovery"]) == (413, RECOVERY[413])


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_without_a_valid_token_a_large_body_is_refused_as_unauthenticated(
    declared: bool,
) -> None:
    app, sent = await call(ANONYMOUS_BYTES + 1, declared=declared, token=False)
    assert len(app.body or b"") <= ANONYMOUS_BYTES
    status, body = answer(sent)
    assert body == {"detail": anonymous_detail(), "recovery": RECOVERY[401]}
    assert status == 401


@pytest.mark.anyio
async def test_without_a_token_a_small_body_reaches_the_app_to_be_refused_there() -> None:
    app, sent = await call(ANONYMOUS_BYTES, declared=True, token=False)
    assert app.body == b"x" * ANONYMOUS_BYTES
    assert sent[0]["status"] == 200


def test_every_package_bound_names_the_unit_the_service_measures() -> None:
    """The advice, the sent detail and the documented example all say what package_bytes counts."""
    assert body_limit.PACKAGE_UNIT == service.PACKAGE_UNIT
    assert service.PACKAGE_UNIT in RECOVERY[413]
    assert service.PACKAGE_UNIT in EXAMPLE_DETAIL[413]
    assert service.PACKAGE_UNIT in body_limit.too_large_detail(10, 5)
    assert service.PACKAGE_UNIT in (body_limit.__doc__ or "")


@pytest.mark.anyio
async def test_the_middlewares_401_carries_the_challenge_a_routes_401_does(
    client: TestClient,
) -> None:
    """Same status, same shape: a client sees WWW-Authenticate: Bearer on either 401."""
    route = client.get("/api/sessions/v1")
    assert route.status_code == 401
    _, sent = await call(ANONYMOUS_BYTES + 1, declared=True, token=False)
    raw = sent[0]["headers"]
    assert isinstance(raw, list)
    headers = {bytes(k).decode(): bytes(v).decode() for k, v in raw}
    assert headers["www-authenticate"] == route.headers["www-authenticate"] == "Bearer"
    assert set(answer(sent)[1]) == set(route.json())


# One request, two Authorization headers: the rule is one header, not one identity.
ADA_VALUE = authorization(TOKEN[OWNER.id]).encode()
CLEO_VALUE = authorization(TOKEN[REVIEWER.id]).encode()
TWO_HEADERS = {
    "two-actors": [(b"authorization", ADA_VALUE), (b"authorization", CLEO_VALUE)],
    "second-empty": [(b"authorization", ADA_VALUE), (b"authorization", b"")],
    "same-token": [(b"authorization", ADA_VALUE), (b"authorization", ADA_VALUE)],
    "name-case": [(b"authorization", ADA_VALUE), (b"Authorization", ADA_VALUE)],
}
REFUSAL = several_authorizations(2)


async def limited_call(path: str, headers: object) -> tuple[Recorder, list[Message], list[Message]]:
    """One request through the limit with ``headers`` as the scope holds them."""
    app = Recorder()
    tokens = [TOKEN[OWNER.id], TOKEN[REVIEWER.id]]
    limited = BodyLimit(app, package_bytes=SMALL, mcp_path=MCP_PATH, tokens=tokens)
    reads: list[Message] = []
    sent: list[Message] = []

    async def receive() -> Message:
        reads.append({})
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {"type": "http", "path": path, "headers": headers}
    await limited(scope, receive, send)
    return app, reads, sent


@pytest.mark.anyio
@pytest.mark.parametrize("container", [list, tuple])
@pytest.mark.parametrize("path", ["/api/x", "/healthz", MCP_PATH], ids=["rest", "public", "mcp"])
@pytest.mark.parametrize("headers", TWO_HEADERS.values(), ids=TWO_HEADERS.keys())
async def test_two_authorization_headers_are_refused_before_the_body_is_read(
    path: str,
    headers: list[tuple[bytes, bytes]],
    container: Callable[[list[tuple[bytes, bytes]]], object],
) -> None:
    """Whatever sequence the scope holds its headers in (ASGI allows any)."""
    app, reads, sent = await limited_call(path, container([*headers, (b"content-length", b"2")]))
    assert not reads  # refused unread
    assert app.body is None  # and the app never ran
    status, body = answer(sent)
    assert status == 401
    raw = sent[0]["headers"]
    assert isinstance(raw, list)
    assert (b"www-authenticate", b"Bearer") in raw
    if path == MCP_PATH:
        error = body["error"]
        assert isinstance(error, dict)
        assert error["message"] == f"{REFUSAL} Next: {RECOVERY[401]}"
    else:
        assert body == {"detail": REFUSAL, "recovery": RECOVERY[401]}


def mcp_raw(client: TestClient, tool: str, headers: list[tuple[str, str]]) -> Response:
    raw = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": {"retry_key": "two-headers", "content": guide_data()},
        },
    }
    accept = [
        ("content-type", "application/json"),
        ("accept", "application/json, text/event-stream"),
    ]
    return client.post(MCP_PATH, content=json.dumps(raw).encode(), headers=[*headers, *accept])


def guide_data() -> dict[str, object]:
    return guide().model_dump(mode="json")


async def passthrough(self: BodyLimit, scope: Scope, receive: Receive, send: Send) -> None:
    await self.app(scope, receive, send)


@pytest.mark.parametrize("layer", ["body-limit", "adapters"])
@pytest.mark.parametrize(
    "values",
    [
        [TOKEN[OWNER.id], TOKEN[REVIEWER.id]],
        [TOKEN[OWNER.id], TOKEN[OWNER.id]],
    ],
    ids=["two-actors", "same-token"],
)
def test_two_tokens_get_the_same_refusal_on_rest_and_mcp(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    layer: str,
    values: list[str],
) -> None:
    """The outermost layer refuses; without it, each adapter refuses the same way on its own."""
    if layer == "adapters":
        monkeypatch.setattr(BodyLimit, "__call__", passthrough)
    headers = [("authorization", authorization(value)) for value in values]
    create = {"content": guide_data(), "retry_key": "two-headers"}
    with capture_logs() as logged:
        rest = client.post(API, json=create, headers=headers)
        mcp = mcp_raw(client, "sessions_create_session", headers)
    assert rest.status_code == 401
    assert rest.json() == {"detail": REFUSAL, "recovery": RECOVERY[401]}
    assert rest.headers["www-authenticate"] == "Bearer"
    expected = f"{REFUSAL} Next: {RECOVERY[401]}"
    if layer == "body-limit":
        assert mcp.status_code == 401
        assert mcp.json()["error"]["message"] == expected
    else:  # the tool error, as every MCP refusal is
        result = mcp.json()["result"]
        assert result["isError"] is True
        assert result["content"][0]["text"] == expected
    # Nothing was written, and neither token reached a log line.
    assert client.get(API, headers=ADA).json()["sessions"] == []
    logs = caplog.text + json.dumps(logged, default=str)
    assert all(value not in logs for value in values)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/healthz", MCP_PATH], ids=["public", "mcp"])
@pytest.mark.parametrize(
    "headers",
    [
        {b"authorization": ADA_VALUE},  # a mapping, not a sequence of pairs
        [(b"authorization", ADA_VALUE), ("authorization", "Bearer x")],  # a pair not of bytes
    ],
    ids=["mapping", "text-pair"],
)
async def test_headers_that_cannot_be_read_are_refused_unread(path: str, headers: object) -> None:
    """Never taken to carry no Authorization header: refused before anything is read."""
    app, reads, sent = await limited_call(path, headers)
    assert not reads
    assert app.body is None
    status, _ = answer(sent)
    assert status == 401


def test_one_header_with_two_tokens_joined_is_the_ordinary_401(client: TestClient) -> None:
    """Two valid tokens in one header are no token: the usual refusal, and nothing written."""
    joined = [
        ("authorization", f"{authorization(TOKEN[OWNER.id])}, {authorization(TOKEN[REVIEWER.id])}")
    ]
    rest = client.post(API, json={"content": guide_data(), "retry_key": "joined"}, headers=joined)
    assert rest.status_code == 401
    assert rest.json() == {"detail": EXAMPLE_DETAIL[401], "recovery": RECOVERY[401]}
    mcp = mcp_raw(client, "sessions_create_session", joined)
    assert mcp.json()["result"]["isError"] is True
    assert (
        mcp.json()["result"]["content"][0]["text"] == f"{EXAMPLE_DETAIL[401]} Next: {RECOVERY[401]}"
    )
    assert client.get(API, headers=ADA).json()["sessions"] == []
