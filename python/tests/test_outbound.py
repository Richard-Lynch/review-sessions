"""The integrations' shared machinery (``outbound``), against httpx2's MockTransport (no sockets).

managed by template-core, with the code it tests.
"""

import asyncio
import json
from collections.abc import Awaitable
from traceback import format_exception

import httpx2
import logfire
import pytest
import structlog
from logfire.testing import CaptureLogfire
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from review_sessions import observability
from review_sessions.outbound.errors import (
    Errors,
    NotFoundError,
    OutboundError,
    RejectedError,
    UnavailableError,
)
from review_sessions.outbound.http import (
    DEFAULT_TIMEOUT,
    USER_AGENT,
    BaseUrl,
    BaseUrlError,
    make_client,
    path_segment,
    translate,
)

HIDDEN = "made-up-value"


class ProbeError(OutboundError):
    pass


class ProbeNotFoundError(ProbeError, NotFoundError):
    pass


class ProbeUnavailableError(ProbeError, UnavailableError):
    pass


class ProbeRejectedError(ProbeError, RejectedError):
    pass


ERRORS = Errors(
    base=ProbeError,
    not_found=ProbeNotFoundError,
    unavailable=ProbeUnavailableError,
    rejected=ProbeRejectedError,
)


@pytest.mark.anyio
async def test_requests_carry_the_base_url_user_agent_and_headers() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"ok": True})

    transport = httpx2.MockTransport(handler)
    headers = {"Authorization": "Bearer k"}
    async with make_client("https://api.example", headers=headers, transport=transport) as client:
        assert (await client.get("/items")).json() == {"ok": True}

    (request,) = seen
    assert str(request.url) == "https://api.example/items"
    assert request.headers["User-Agent"] == USER_AGENT
    assert request.headers["Authorization"] == "Bearer k"


@pytest.mark.anyio
async def test_clients_always_have_a_timeout() -> None:
    async with make_client("https://api.example") as client:
        assert client.timeout == DEFAULT_TIMEOUT


@pytest.mark.parametrize(
    ("status", "raised"),
    [
        (404, ProbeNotFoundError),
        (410, ProbeNotFoundError),
        (408, ProbeUnavailableError),
        (429, ProbeUnavailableError),
        (500, ProbeUnavailableError),
        (503, ProbeUnavailableError),
        (400, ProbeRejectedError),
        (401, ProbeRejectedError),
        (403, ProbeRejectedError),
        (422, ProbeRejectedError),
        (302, ProbeError),
    ],
)
@pytest.mark.anyio
async def test_an_error_status_is_the_ports_error_of_its_kind(
    status: int, raised: type[ProbeError]
) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(status))
    async with make_client("https://api.example", transport=transport) as client:
        with pytest.raises(ProbeError) as caught:
            async with translate(ERRORS):
                (await client.get("/items/1")).raise_for_status()
    assert type(caught.value) is raised
    assert isinstance(caught.value.__context__, httpx2.HTTPStatusError)
    assert str(caught.value) == f"GET api.example: HTTP {status}"


@pytest.mark.parametrize(
    "failure",
    [httpx2.ReadTimeout("slow"), httpx2.ConnectTimeout("slow"), httpx2.ConnectError("down")],
)
@pytest.mark.anyio
async def test_a_timeout_or_connection_failure_is_unavailable(
    failure: httpx2.TransportError,
) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise failure

    async with make_client(
        "https://api.example", transport=httpx2.MockTransport(handler)
    ) as client:
        with pytest.raises(ProbeUnavailableError) as caught:
            async with translate(ERRORS):
                await client.get("/items/1")
    assert caught.value.__context__ is failure


@pytest.mark.anyio
async def test_a_failure_raised_without_a_request_is_translated_too() -> None:
    async def fail() -> None:
        async with translate(ERRORS):
            msg = "slow"
            raise httpx2.ReadTimeout(msg)

    with pytest.raises(ProbeUnavailableError, match="request: ReadTimeout"):
        await fail()


@pytest.mark.anyio
async def test_an_unreadable_answer_is_the_ports_base_error() -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, text="not json"))
    async with make_client("https://api.example", transport=transport) as client:
        with pytest.raises(ProbeError) as caught:
            async with translate(ERRORS):
                (await client.get("/items/1")).json()
    assert type(caught.value) is ProbeError
    assert isinstance(caught.value.__context__, ValueError)


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    by_size: dict[str, int] = Field(alias="sizes")


@pytest.fixture(params=[True, False], ids=["json", "console"])
def logs(request: pytest.FixtureRequest) -> None:
    """The app's own logging. Before ``capfire`` in a test, which then takes over the traces."""
    observability.configure(service="test", json=request.param, export_telemetry=False)


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (httpx2.Response(503, text=HIDDEN), "GET api.example: HTTP 503"),
        (httpx2.Response(302, headers={"Location": HIDDEN}), "GET api.example: HTTP 302"),
        (httpx2.RemoteProtocolError(HIDDEN), "GET api.example: RemoteProtocolError"),
        (httpx2.Response(200, text=HIDDEN), "unreadable answer: JSONDecodeError"),
        (
            httpx2.Response(200, json={"id": 1, "sizes": {HIDDEN: HIDDEN}, HIDDEN: 1}),
            "unreadable answer: Item: id (string_type), sizes.* (int_parsing), * (extra_forbidden)",
        ),
    ],
    ids=["status", "redirect", "transport", "not-json", "invalid"],
)
@pytest.mark.usefixtures("logs")
@pytest.mark.anyio
async def test_a_failure_says_what_failed_but_never_the_url_or_the_answer(
    outcome: httpx2.Response | httpx2.TransportError,
    message: str,
    capfire: CaptureLogfire,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Not in the message, the traceback, the logs or the trace."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        if isinstance(outcome, httpx2.Response):
            return outcome
        raise outcome

    async def call() -> None:
        base_url = f"https://{HIDDEN}:{HIDDEN}@api.example/{HIDDEN}"
        async with (
            make_client(base_url, transport=httpx2.MockTransport(handler)) as client,
            translate(ERRORS),
        ):
            response = await client.get("/items", params={"key": HIDDEN})
            Item.model_validate(response.raise_for_status().json())

    with pytest.raises(ProbeError) as caught, logfire.span("call"):
        await call()
    assert str(caught.value) == message
    structlog.get_logger().error("failed", exc_info=caught.value)

    traceback = "".join(format_exception(caught.value))
    trace = json.dumps(capfire.exporter.exported_spans_as_dict())
    for shown in (traceback, capsys.readouterr().out, trace):
        assert "ProbeError" in shown or "ProbeUnavailableError" in shown
        assert HIDDEN not in shown


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/undecodable", "GET api.example: DecodingError"),
        ("/loop", "GET api.example: TooManyRedirects"),
        (f"https://user:{HIDDEN}/@api.example", "no request made: InvalidURL"),
    ],
)
@pytest.mark.anyio
async def test_httpx2s_other_failures_are_the_ports_base_error(path: str, message: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/loop":
            return httpx2.Response(302, headers={"Location": f"/loop?key={HIDDEN}"})
        body = httpx2.ByteStream(HIDDEN.encode())
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=body)

    transport = httpx2.MockTransport(handler)
    async with make_client("https://api.example", transport=transport) as client:
        with pytest.raises(ProbeError) as caught:
            async with translate(ERRORS):
                await client.get(path, follow_redirects=True)
    assert type(caught.value) is ProbeError
    assert str(caught.value) == message
    assert HIDDEN not in "".join(format_exception(caught.value))


async def in_tasks(*calls: Awaitable[object]) -> None:
    async def run(call: Awaitable[object]) -> None:
        await call

    async with translate(ERRORS), asyncio.TaskGroup() as tasks:
        for call in calls:
            tasks.create_task(run(call))


async def answer(status: int) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(status))
    async with make_client("https://api.example", transport=transport) as client:
        (await client.get("/items", params={"key": HIDDEN})).raise_for_status()


async def fail(error: Exception) -> None:
    raise error


@pytest.mark.parametrize(
    ("statuses", "raised", "message"),
    [
        ([404], ProbeNotFoundError, "GET api.example: HTTP 404"),
        (
            [503, 429, 503],
            ProbeUnavailableError,
            "GET api.example: HTTP 503; GET api.example: HTTP 429",
        ),
        ([404, 503], ProbeError, "GET api.example: HTTP 404; GET api.example: HTTP 503"),
    ],
    ids=["one", "one-kind", "two-kinds"],
)
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.anyio
async def test_a_task_groups_failures_are_one_error_of_the_port(
    statuses: list[int], raised: type[ProbeError], message: str, *, nested: bool
) -> None:
    async def call() -> None:
        async with asyncio.TaskGroup() as tasks:
            for status in statuses:
                tasks.create_task(answer(status))

    with pytest.raises(ProbeError) as caught:
        await (in_tasks(call()) if nested else in_tasks(*map(answer, statuses)))
    assert type(caught.value) is raised
    assert str(caught.value) == message
    assert HIDDEN not in "".join(format_exception(caught.value))


@pytest.mark.anyio
async def test_a_bug_in_a_task_group_stays_what_it_is_beside_the_ports_error() -> None:
    bug = KeyError("a bug")
    with pytest.raises(ExceptionGroup) as caught:
        await in_tasks(answer(404), fail(bug), answer(404))
    known, unknown = caught.value.exceptions
    assert type(known) is ProbeNotFoundError
    assert unknown is bug
    assert HIDDEN not in "".join(format_exception(caught.value))

    with pytest.raises(ExceptionGroup) as caught:
        await in_tasks(fail(bug))
    assert caught.value.exceptions == (bug,)


@pytest.mark.anyio
async def test_the_ports_own_error_from_a_task_is_raised_itself() -> None:
    own = ProbeRejectedError("no")
    with pytest.raises(ProbeRejectedError) as caught:
        await in_tasks(fail(own))
    assert caught.value is own


@pytest.mark.anyio
async def test_a_cancelled_task_group_stays_cancelled() -> None:
    started = asyncio.Event()

    async def wait() -> None:
        started.set()
        await asyncio.Event().wait()

    call = asyncio.create_task(in_tasks(wait()))
    await started.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


class ProbeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OUTBOUND_PROBE_", hide_input_in_errors=True)

    base_url: BaseUrl = "https://api.example"
    api_key: SecretStr


ADVICE = (
    "a base URL is https://host/path; percent-encode what comes before the host, "
    "and write an @ after the host as %40"
)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:pass/word@api.example",
        "https://user:pass#word@api.example",
        "https://user:12/word@api.example",  # to httpx2, host "user" and port 12
        "https://user:p@ss/word@api.example",  # here host "ss"
        "https://pass/word@api.example",  # and here host "pass", of a token
        "https://api.example/@scope",
        "https://api.example?user=a@b",
        "user:pass@api.example",
        "htps://user:pass@api.example",
        "https://user:pass@",
        "https://api.example\n",
    ],
)
def test_a_base_url_that_cant_be_used_is_refused_without_showing_it(
    base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the settings are read, which names the setting, and where a client is built."""
    monkeypatch.setenv("OUTBOUND_PROBE_BASE_URL", base_url)
    monkeypatch.setenv("OUTBOUND_PROBE_API_KEY", "k")
    with pytest.raises(ValidationError) as invalid:
        ProbeSettings()
    with pytest.raises(BaseUrlError) as refused:
        make_client(base_url)

    assert "ProbeSettings\nbase_url\n" in str(invalid.value)
    for error in (invalid.value, refused.value):
        assert ADVICE in str(error)
        shown = "".join(format_exception(error))
        assert not [part for part in ("user:", "pass/", "'pass'", "word@") if part in shown]


@pytest.mark.anyio
async def test_a_token_split_by_a_slash_is_never_the_host_of_a_request() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(503)

    with pytest.raises(ProbeError) as caught:
        async with (
            translate(ERRORS),
            make_client(
                f"https://{HIDDEN}/token@api.example", transport=httpx2.MockTransport(handler)
            ) as client,
        ):
            (await client.get("/items")).raise_for_status()
    assert str(caught.value) == "no request made: BaseUrlError"
    assert HIDDEN not in "".join(format_exception(caught.value))
    assert not sent


def test_logfire_keeps_the_advice_for_a_base_url(
    capfire: CaptureLogfire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its scrubber replaces a whole message for one word such as "password"."""
    monkeypatch.setenv("OUTBOUND_PROBE_BASE_URL", "api.example")
    monkeypatch.setenv("OUTBOUND_PROBE_API_KEY", "k")
    with pytest.raises(ValidationError), logfire.span("startup"):
        ProbeSettings()
    (span,) = capfire.exporter.exported_spans_as_dict()
    assert ADVICE in span["events"][0]["attributes"]["exception.message"]


@pytest.mark.anyio
async def test_an_escaped_at_in_a_base_url_is_sent_as_it_is() -> None:
    async with make_client("https://api.example/%40scope") as client:
        request = client.build_request("GET", "/items")
    assert request.url.raw_path == b"/%40scope/items"


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "http://localhost:8000",
        "http://[::1]:8000/v1/",
        "https://user:p%2Fa%40ss@api.example/v1",
        "https://api.example:8443/%40scope",
    ],
)
@pytest.mark.anyio
async def test_a_usable_base_url_is_kept(base_url: str) -> None:
    async with make_client(base_url) as client:
        assert str(client.base_url).rstrip("/") == base_url.rstrip("/")


@pytest.mark.parametrize(
    ("value", "segment"),
    [
        ("a/b", b"a%2Fb"),
        ("../x", b"..%2Fx"),
        ("50%", b"50%25"),
        ("%2e%2e", b"%252e%252e"),
        ("a?b#c", b"a%3Fb%23c"),
        ("a b", b"a%20b"),
        ("é", b"%C3%A9"),
        ("...", b"..."),
    ],
)
@pytest.mark.anyio
async def test_a_path_segment_arrives_as_one_segment(value: str, segment: bytes) -> None:
    async with make_client("https://api.example/v1") as client:
        request = client.build_request("GET", f"/items/{path_segment(value, ERRORS)}")
    assert request.url.raw_path == b"/v1/items/" + segment


@pytest.mark.parametrize(
    "value",
    ["", ".", "..", "\ud800", "x" * 70_000],
    ids=["empty", "dot", "dots", "surrogate", "too-long"],
)
def test_a_value_that_cant_be_a_segment_is_not_found(value: str) -> None:
    with pytest.raises(ProbeNotFoundError, match="no request made"):
        path_segment(value, ERRORS)


@pytest.mark.anyio
async def test_the_ports_own_errors_pass_through() -> None:
    async def fail() -> None:
        async with translate(ERRORS):
            msg = "gone"
            raise ProbeNotFoundError(msg)

    with pytest.raises(ProbeNotFoundError):
        await fail()
