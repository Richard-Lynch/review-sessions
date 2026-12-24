"""What a client meets today when it follows our own texts after a reordered resend.

https://github.com/Richard-Lynch/review-sessions/issues/37: an honest retry whose as-sent input
arrives with its keys in another order is refused as reusing its key. These tests record what
happens next when a client follows each answer's recovery text literally, through a real MCP
client session (and REST for import). They assert today's behaviour, defects included: they
are evidence for the owner's choice, not a specification.
"""

from collections.abc import AsyncIterator, Callable

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.sessions.domain.models import Actor, Data
from tests.conftest import app_settings, authorization
from tests.modules.sessions.conftest import OWNER, TOKEN, guide
from tests.modules.sessions.test_rest import ADA, API

pytestmark = pytest.mark.anyio
type MCP = Client[StreamableHttpTransport]
type Connect = Callable[[Actor], MCP]


@pytest.fixture
async def app(module: Module) -> AsyncIterator[FastAPI]:
    served = create_app(app_settings(), modules=(module,))
    async with served.router.lifespan_context(served):
        yield served


@pytest.fixture
def connect(app: FastAPI) -> Connect:
    """A real MCP client session over the app, as test_mcp.py connects."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        *,
        follow_redirects: bool = True,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://review.test",
            headers=headers,
            timeout=timeout,
            auth=auth,
            follow_redirects=follow_redirects,
        )

    def client(actor: Actor) -> MCP:
        headers = {"Authorization": authorization(TOKEN[actor.id])}
        return Client(
            StreamableHttpTransport(
                "http://review.test/mcp", headers=headers, httpx_client_factory=factory
            )
        )

    return client


REUSED = (
    "Retry key was used with different input Next: Send this input under a new retry key,"
    " or resend the original input to get its result."
)
STALE = (
    "Version conflict: your change was kept for recovery. Refresh and re-apply it. Next: Reload"
    " the session and re-apply your change on the latest version under the same retry key,"
    " which settles its kept copy."
)
FIX = "Next: Fix the request as the detail says, then send it again."


class Agent:
    """An MCP client that does what each answer's text says, and keeps the answers."""

    def __init__(self, client: MCP) -> None:
        self.client = client
        self.sid = ""
        self.answers: list[str] = []

    async def call(self, tool: str, args: Data) -> Data:
        try:
            result = await self.client.call_tool(tool, args)
        except ToolError as error:
            self.answers.append(str(error))
            return {}
        self.answers.append("ok")
        body = result.structured_content
        assert isinstance(body, dict)
        return body

    async def start(self, key: str) -> int:
        made = await self.call(
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": key},
        )
        self.sid = str(made["id"])
        return int(str(made["version"]))

    async def change(self, version: int, key: str, command: Data) -> Data:
        args: Data = {"sid": self.sid, "version": version, "retry_key": key, "command": command}
        return await self.call("sessions_change_session", args)

    async def latest(self) -> Data:
        return await self.call("sessions_get_session", {"sid": self.sid})

    async def follow(self, version: int, key: str, command: Data) -> None:
        """After a reused-key answer: a new key at the version read; if stale, reload and
        re-apply on the latest version under that same new key, as the two texts say."""
        if await self.change(version, key, command):
            return
        now = await self.latest()
        await self.change(int(str(now["version"])), key, command)

    async def items(self) -> list[Data]:
        content = (await self.latest())["content"]
        assert isinstance(content, dict)
        found = content["items"]
        assert isinstance(found, list)
        return [item for item in found if isinstance(item, dict)]


@pytest.mark.parametrize("reordered", [True, False])
async def test_an_add_item_without_an_id_can_end_as_a_duplicate(
    connect: Connect, reordered: bool
) -> None:
    """C1. With the keys reordered, following the texts literally adds the item twice."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1")
        data: Data = {"kind": "task", "title": "Buy"}
        await agent.change(version, "k", {"action": "add_item", "data": data})
        again: Data = {"title": "Buy", "kind": "task"} if reordered else data
        if await agent.change(version, "k", {"action": "add_item", "data": again}):
            assert not reordered  # the same order replays
            assert [i["title"] for i in await agent.items()] == ["Buy"]
            return
        await agent.follow(version, "k-new", {"action": "add_item", "data": again})
        assert agent.answers == ["ok", "ok", REUSED, STALE, "ok", "ok"]
        titles = [i["title"] for i in await agent.items()]
        assert titles == ["Buy", "Buy"]  # two items, each with its own generated id


async def test_an_add_item_with_an_id_ends_at_a_duplicate_id_refusal(connect: Connect) -> None:
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1-id")
        data: Data = {"id": "T1", "kind": "task", "title": "Buy"}
        await agent.change(version, "k", {"action": "add_item", "data": data})
        swapped: Data = {"title": "Buy", "id": "T1", "kind": "task"}
        await agent.change(version, "k", {"action": "add_item", "data": swapped})
        await agent.follow(version, "k-new", {"action": "add_item", "data": swapped})
        assert agent.answers == ["ok", "ok", REUSED, STALE, "ok", f"Duplicate ID {FIX}"]
        assert [i["id"] for i in await agent.items()] == ["T1"]


async def test_a_patch_item_is_applied_again_as_a_new_version(connect: Connect) -> None:
    """The patch is idempotent, so the content ends the same, but one more version is written."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1-patch")
        added = await agent.change(
            version,
            "add",
            {"action": "add_item", "data": {"id": "T1", "kind": "task", "title": "x"}},
        )
        version = int(str(added["version"]))
        patch: Data = {"id": "T1", "title": "Sell", "body": "B"}
        await agent.change(version, "k", {"action": "patch_item", "data": patch})
        swapped: Data = {"body": "B", "title": "Sell", "id": "T1"}
        await agent.change(version, "k", {"action": "patch_item", "data": swapped})
        await agent.follow(version, "k-new", {"action": "patch_item", "data": swapped})
        assert agent.answers == ["ok", "ok", "ok", REUSED, STALE, "ok", "ok"]
        items = await agent.items()
        assert [(i["title"], i["body"]) for i in items] == [("Sell", "B")]
        assert (await agent.latest())["version"] == version + 2  # the patch, then the reapply


async def test_a_link_with_an_explicit_null_ends_at_already_linked(connect: Connect) -> None:
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("i3")
        for key in ("A", "B"):
            item: Data = {"id": key, "kind": "task", "title": key}
            version = int(
                str(
                    (await agent.change(version, key, {"action": "add_item", "data": item}))[
                        "version"
                    ]
                )
            )
        link: Data = {"id": "A", "relation": "related", "target": "B"}
        await agent.change(version, "k", {"action": "link", "data": link})
        nulled: Data = {**link, "position": None}
        await agent.change(version, "k", {"action": "link", "data": nulled})
        await agent.follow(version, "k-new", {"action": "link", "data": nulled})
        assert agent.answers[-5:] == ["ok", REUSED, STALE, "ok", f"Already linked {FIX}"]
        related = [i.get("related") for i in await agent.items() if i["id"] == "A"]
        assert related == [["B"]]


@pytest.mark.parametrize("reordered", [True, False])
def test_an_import_resent_reordered_can_end_as_a_second_session(
    client: TestClient, reordered: bool
) -> None:
    """C2. Following the texts literally after a reordered package resend imports it again,
    as a second session under a new package ID."""
    body = {"content": guide().model_dump(mode="json"), "retry_key": "c2-create"}
    sid = client.post(API, json=body, headers=ADA).json()["id"]
    package = client.get(f"{API}/{sid}/package", headers=ADA).json() | {"id": "C2-copy-0001"}
    first = client.post(f"{API}/import", json={"package": package, "retry_key": "k"}, headers=ADA)
    assert first.status_code == 200
    again = {key: package[key] for key in reversed(list(package))} if reordered else package
    resent = client.post(f"{API}/import", json={"package": again, "retry_key": "k"}, headers=ADA)
    if not reordered:
        assert resent.status_code == 200
        assert resent.json() == first.json()  # the same order replays
        return
    assert (resent.status_code, resent.json()) == (
        409,
        {
            "detail": "Retry key was used with different input",
            "recovery": (
                "Send this input under a new retry key, or resend the original input to get its"
                " result."
            ),
        },
    )
    new_key = client.post(
        f"{API}/import", json={"package": again, "retry_key": "k-new"}, headers=ADA
    )
    assert (new_key.status_code, new_key.json()) == (
        409,
        {
            "detail": "Session ID collision: a session with this ID already exists",
            "recovery": "Import under a new package ID; a session with this ID already exists.",
        },
    )
    moved = again | {"id": "C2-copy-0002"}
    second = client.post(
        f"{API}/import", json={"package": moved, "retry_key": "k-new"}, headers=ADA
    )
    assert second.status_code == 200
    titles = {
        s["id"]: s["title"]
        for s in client.get(API, headers=ADA).json()["sessions"]
        if s["id"] in {"C2-copy-0001", "C2-copy-0002"}
    }
    assert titles == {"C2-copy-0001": first.json()["title"], "C2-copy-0002": first.json()["title"]}
