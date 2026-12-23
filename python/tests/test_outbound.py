"""The integrations' shared machinery (``outbound``), against httpx2's MockTransport (no sockets).

managed by template-core, with the code it tests.
"""

import httpx2
import pytest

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
    make_client,
    translate,
)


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
    assert isinstance(caught.value.__cause__, httpx2.HTTPStatusError)
    assert str(status) in str(caught.value)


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
    assert caught.value.__cause__ is failure


@pytest.mark.anyio
async def test_an_unreadable_answer_is_the_ports_base_error() -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, text="not json"))
    async with make_client("https://api.example", transport=transport) as client:
        with pytest.raises(ProbeError) as caught:
            async with translate(ERRORS):
                (await client.get("/items/1")).json()
    assert type(caught.value) is ProbeError
    assert isinstance(caught.value.__cause__, ValueError)


@pytest.mark.anyio
async def test_the_ports_own_errors_pass_through() -> None:
    async def fail() -> None:
        async with translate(ERRORS):
            msg = "gone"
            raise ProbeNotFoundError(msg)

    with pytest.raises(ProbeNotFoundError):
        await fail()
