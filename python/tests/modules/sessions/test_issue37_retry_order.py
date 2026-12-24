"""Where a client ends when it follows our texts after a refused retry.

https://github.com/Richard-Lynch/review-sessions/issues/37: under option O1 a retry is compared
by its canonical input, so typed keys may come in any order, but a free-form value (an item's
`custom`, say) resent with its keys in another order is still refused as reusing its key. The
sequences below reorder such a value. The texts' properties are checked on what is served, and
the client below picks its next step from the served text, so a text that offers a new key
before the re-read leads it to a second item. The tests that send a new key anyway record where
that still leads: evidence, not a specification. The tests marked O1 pin what replays.
"""

from collections.abc import AsyncIterator, Callable

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from pydantic import JsonValue

from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.sessions.adapters.gateway import recovery_text
from review_sessions.modules.sessions.domain.feedback import RETRY_KEY
from review_sessions.modules.sessions.domain.models import Actor, Data, RetryKeyReusedError
from tests.conftest import app_settings, authorization
from tests.modules.sessions.conftest import OWNER, REVIEWER, TOKEN, guide
from tests.modules.sessions.test_rest import ADA, API, CLEO, Http

pytestmark = pytest.mark.anyio
type MCP = Client[StreamableHttpTransport]
type Connect = Callable[[Actor], MCP]

REUSED = "Retry key was used with different input"
STALE = "Version conflict: your change was kept for recovery. Refresh and re-apply it."
WRITE_TOOLS = {
    "sessions_create_session",
    "sessions_import_package",
    "sessions_change_session",
    "sessions_apply_action",
    "sessions_record_feedback",
    "sessions_sign_revision",
}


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


def rereads_first(text: str) -> bool:
    """Whether a text sends the client to re-read before it mentions any new retry key."""
    reread = text.find("Re-read")
    renew = text.find("new retry key")
    return reread >= 0 and (renew < 0 or reread < renew)


def says_reread_first(recovery: str) -> None:
    """The reused-key text's properties, as served."""
    assert "Send this input under a new retry key" not in recovery  # the old offer
    assert rereads_first(recovery)
    assert "exactly as the attempt that committed sent it" in recovery
    assert "`version` included" in recovery
    assert "after a create" in recovery
    assert "list your sessions" in recovery
    assert "after an import" in recovery
    assert "history lists every committed change to the shared session" in recovery
    assert "find your own write" in recovery
    assert "A private note is not in it: read your own notes instead" in recovery


def says_read_the_session(recovery: str) -> None:
    """The collision text's properties, as served."""
    assert "read it" in recovery
    assert "own earlier import" in recovery
    assert "If it is not, and you mean a separate session" in recovery
    assert "makes a second session" in recovery


def detail(answer: str) -> str:
    return answer.split(" Next: ", 1)[0]


def recovery(answer: str) -> str:
    return answer.split(" Next: ", 1)[1]


class Agent:
    """An MCP client that keeps every answer (``"ok"`` or the tool error's text)."""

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

    async def create(self, key: str, content: Data | None = None) -> Data:
        args: Data = {"content": content or guide().model_dump(mode="json"), "retry_key": key}
        return await self.call("sessions_create_session", args)

    async def start(self, key: str) -> int:
        made = await self.create(key)
        self.sid = str(made["id"])
        return int(str(made["version"]))

    async def change(self, version: int, key: str, command: Data) -> Data:
        args: Data = {"sid": self.sid, "version": version, "retry_key": key, "command": command}
        return await self.call("sessions_change_session", args)

    async def latest(self) -> Data:
        return await self.call("sessions_get_session", {"sid": self.sid})

    async def renew(self, version: int, key: str, command: Data) -> None:
        """Send ``command`` under a new key at the version read; if stale, reload and re-apply
        it on the latest version under that same new key."""
        if await self.change(version, key, command):
            return
        now = await self.latest()
        await self.change(int(str(now["version"])), key, command)

    async def recover(
        self, version: int, command: Data, landed: Callable[[list[Data]], bool]
    ) -> None:
        """Do what the last answer's text says first: re-read and stop if the change landed;
        if the text offers a new key first (or the change is not there), send it under one."""
        if rereads_first(self.answers[-1]) and landed(await self.items()):
            return
        await self.renew(version, "k-new", command)

    async def items(self) -> list[Data]:
        content = (await self.latest())["content"]
        assert isinstance(content, dict)
        found = content["items"]
        assert isinstance(found, list)
        return [item for item in found if isinstance(item, dict)]

    async def link(self, version: int, key: str) -> Data:
        data: Data = {"id": "A", "relation": "related", "target": "B"}
        return await self.change(version, key, {"action": "link", "data": data})

    async def two_items(self, version: int) -> int:
        for key in ("A", "B"):
            item: Data = {"id": key, "kind": "task", "title": key}
            made = await self.change(version, key, {"action": "add_item", "data": item})
            version = int(str(made["version"]))
        return version


def free_form_swapped(value: JsonValue) -> JsonValue:
    """``value`` with every ``{"a": 1, "b": 2}`` written ``{"b": 2, "a": 1}``, wherever it is:
    only a free-form value's key order differs, and a package stays consistent."""
    if isinstance(value, dict):
        if value == {"a": 1, "b": 2}:
            return {"b": 2, "a": 1}
        return {key: free_form_swapped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [free_form_swapped(item) for item in value]
    return value


def titled(title: str) -> Callable[[list[Data]], bool]:
    return lambda items: any(item.get("title") == title for item in items)


@pytest.mark.parametrize("reordered", [True, False])
async def test_an_add_item_without_an_id_ends_as_one_item(
    connect: Connect, reordered: bool
) -> None:
    """C1. With a free-form value's keys reordered (still compared as sent), a client that
    follows the served text re-reads, finds its item and stops; resending the input exactly as
    first sent returns the first result."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1")
        data: Data = {"kind": "task", "title": "Buy", "custom": {"a": 1, "b": 2}}
        await agent.change(version, "k", {"action": "add_item", "data": data})
        again: Data = {**data, "custom": {"b": 2, "a": 1}} if reordered else data
        if await agent.change(version, "k", {"action": "add_item", "data": again}):
            assert not reordered  # the same order replays
            assert [i["title"] for i in await agent.items()] == ["Buy"]
            return
        assert detail(agent.answers[-1]) == REUSED
        await agent.recover(version, {"action": "add_item", "data": again}, titled("Buy"))
        assert [i["title"] for i in await agent.items()] == ["Buy"]
        says_reread_first(recovery(agent.answers[2]))
        first = await agent.change(version, "k", {"action": "add_item", "data": data})
        assert first["version"] == version + 1  # exactly as first sent: the first result
        assert [i["title"] for i in await agent.items()] == ["Buy"]


async def test_an_add_item_without_an_id_under_a_new_key_anyway_is_added_twice(
    connect: Connect,
) -> None:
    """Evidence for the owner's choice: skipping the re-read still makes a second item."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1-anyway")
        data: Data = {"kind": "task", "title": "Buy", "custom": {"a": 1, "b": 2}}
        await agent.change(version, "k", {"action": "add_item", "data": data})
        swapped: Data = {**data, "custom": {"b": 2, "a": 1}}
        await agent.change(version, "k", {"action": "add_item", "data": swapped})
        await agent.renew(version, "k-new", {"action": "add_item", "data": swapped})
        assert [detail(a) for a in agent.answers] == ["ok", "ok", REUSED, STALE, "ok", "ok"]
        assert [i["title"] for i in await agent.items()] == ["Buy", "Buy"]


async def test_an_add_item_with_an_id_ends_at_a_duplicate_id_refusal(connect: Connect) -> None:
    """A client that sends a new key anyway, without the re-read the text asks for."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1-id")
        data: Data = {"id": "T1", "kind": "task", "title": "Buy", "custom": {"a": 1, "b": 2}}
        await agent.change(version, "k", {"action": "add_item", "data": data})
        swapped: Data = {**data, "custom": {"b": 2, "a": 1}}
        await agent.change(version, "k", {"action": "add_item", "data": swapped})
        await agent.renew(version, "k-new", {"action": "add_item", "data": swapped})
        details = [detail(a) for a in agent.answers]
        assert details == ["ok", "ok", REUSED, STALE, "ok", "Duplicate ID"]
        assert [i["id"] for i in await agent.items()] == ["T1"]


async def test_a_patch_item_is_applied_again_as_a_new_version(connect: Connect) -> None:
    """A new key anyway: the patch is idempotent, so the content ends the same, but one more
    version is written."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("c1-patch")
        added = await agent.change(
            version,
            "add",
            {"action": "add_item", "data": {"id": "T1", "kind": "task", "title": "x"}},
        )
        version = int(str(added["version"]))
        patch: Data = {"id": "T1", "title": "Sell", "body": "B", "custom": {"a": 1, "b": 2}}
        await agent.change(version, "k", {"action": "patch_item", "data": patch})
        swapped: Data = {**patch, "custom": {"b": 2, "a": 1}}
        await agent.change(version, "k", {"action": "patch_item", "data": swapped})
        await agent.renew(version, "k-new", {"action": "patch_item", "data": swapped})
        details = [detail(a) for a in agent.answers]
        assert details == ["ok", "ok", "ok", REUSED, STALE, "ok", "ok"]
        items = await agent.items()
        assert [(i["title"], i["body"]) for i in items] == [("Sell", "B")]
        assert (await agent.latest())["version"] == version + 2  # the patch, then the reapply


async def test_a_retry_at_the_version_re_read_is_refused_and_at_its_own_replays(
    connect: Connect,
) -> None:
    """The version is part of the input: after the re-read the text asks for, resending at the
    newer version is other input, and resending at the version the write was sent at replays."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.two_items(await agent.start("w2"))
        made = await agent.link(version, "k")
        assert made["version"] == version + 1
        assert await agent.link(version + 1, "k") == {}
        assert detail(agent.answers[-1]) == REUSED
        assert (await agent.link(version, "k"))["version"] == version + 1


async def test_after_a_version_conflict_the_attempt_that_committed_is_the_re_applied_one(
    connect: Connect,
) -> None:
    """A stale attempt re-applied at the new version under the same key commits there; that
    re-applied attempt is the one a retry resends, and the stale one is other input."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.two_items(await agent.start("w2-stale"))
        other: Data = {"id": "C", "kind": "task", "title": "C"}
        await agent.change(version, "other", {"action": "add_item", "data": other})
        assert await agent.link(version, "k") == {}
        assert detail(agent.answers[-1]) == STALE
        assert (await agent.link(version + 1, "k"))["version"] == version + 2
        assert await agent.link(version, "k") == {}
        assert detail(agent.answers[-1]) == REUSED
        assert (await agent.link(version + 1, "k"))["version"] == version + 2


async def test_a_create_whose_answer_was_lost_is_found_by_resending_it(connect: Connect) -> None:
    """A create's answer is lost and the client resends it changed: the text says how to find
    the session without its ID, and resending the original create returns it."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        content = guide().model_dump(mode="json")
        await agent.create("lost", content)  # its answer never reaches the client
        changed = content | {"title": "Gallery audio guide, retitled"}
        assert await agent.create("lost", changed) == {}
        assert detail(agent.answers[-1]) == REUSED
        says_reread_first(recovery(agent.answers[-1]))
        found = await agent.create("lost", content)
        listed = await agent.call("sessions_list_sessions", {})
        sessions = listed["sessions"]
        assert isinstance(sessions, list)
        ids = [s["id"] for s in sessions if isinstance(s, dict)]
        assert ids == [found["id"]]


@pytest.mark.parametrize("reordered", [True, False])
def test_an_import_resent_reordered_ends_as_one_session(
    client: TestClient, reordered: bool
) -> None:
    """C2. After a package resend with a free-form value reordered (still compared as sent),
    the served texts send the client to read the session its first import made: one session,
    no second import."""
    body = {"content": guide().model_dump(mode="json"), "retry_key": "c2-create"}
    sid = client.post(API, json=body, headers=ADA).json()["id"]
    item = {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}}
    change = {"version": 1, "retry_key": "c2-item", "command": {"action": "add_item", "data": item}}
    assert client.post(f"{API}/{sid}/change", json=change, headers=ADA).status_code == 200
    package = client.get(f"{API}/{sid}/package", headers=ADA).json() | {"id": "C2-copy-0001"}
    first = client.post(f"{API}/import", json={"package": package, "retry_key": "k"}, headers=ADA)
    assert first.status_code == 200
    again = free_form_swapped(package) if reordered else package
    assert isinstance(again, dict)
    resent = client.post(f"{API}/import", json={"package": again, "retry_key": "k"}, headers=ADA)
    if not reordered:
        assert resent.status_code == 200
        assert resent.json() == first.json()  # the same order replays
        return
    assert (resent.status_code, resent.json()["detail"]) == (409, REUSED)
    says_reread_first(resent.json()["recovery"])
    original = {"package": package, "retry_key": "k"}  # exactly as first sent: the first result
    assert client.post(f"{API}/import", json=original, headers=ADA).json() == first.json()
    # A client that sends a new key without reading first meets the collision text.
    new_key = client.post(
        f"{API}/import", json={"package": again, "retry_key": "k-new"}, headers=ADA
    )
    assert new_key.status_code == 409
    says_read_the_session(new_key.json()["recovery"])
    listed = client.get(API, headers=ADA).json()["sessions"]
    copies = [s["id"] for s in listed if s["id"].startswith("C2-")]
    assert copies == ["C2-copy-0001"]


def test_a_private_note_resent_changed_is_found_in_your_own_notes_not_the_history(
    client: TestClient,
) -> None:
    """Note A commits under K; note B under K is refused. The history the text names holds no
    note, as the text says, and the caller's own notes show A."""
    http = Http(client)
    http.create()
    http.change("member", {"id": REVIEWER.id, "role": "reviewer"})
    http.action("publish")
    history = client.get(f"{API}/{http.sid}/history", headers=CLEO).json()
    note = {"retry_key": "K", "item_id": "Q2", "private": True}
    first = http.feedback(CLEO, **note, comment="A")
    assert first.status_code == 200
    refused = http.feedback(CLEO, **note, comment="B")
    assert (refused.status_code, refused.json()["detail"]) == (409, REUSED)
    says_reread_first(refused.json()["recovery"])
    assert client.get(f"{API}/{http.sid}/history", headers=CLEO).json() == history
    mine = client.get(f"{API}/{http.sid}/feedback", params={"scope": "private"}, headers=CLEO)
    assert [event["comment"] for event in mine.json()["events"]] == ["A"]


def retry_key_descriptions(node: object) -> list[object]:
    """Every ``retry_key`` property's description anywhere in a JSON schema, nested ones too."""
    found: list[object] = []
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict) and isinstance(properties.get("retry_key"), dict):
            found.append(properties["retry_key"].get("description"))
        for value in node.values():
            found += retry_key_descriptions(value)
    elif isinstance(node, list):
        for value in node:
            found += retry_key_descriptions(value)
    return found


async def test_every_mcp_write_tool_says_a_retry_resends_the_committed_input(
    connect: Connect,
) -> None:
    async with connect(OWNER) as client:
        tools = await client.list_tools()
    found = {tool.name: retry_key_descriptions(tool.input_schema) for tool in tools}
    found = {name: descriptions for name, descriptions in found.items() if descriptions}
    assert set(found) == WRITE_TOOLS
    assert {d for descriptions in found.values() for d in descriptions} == {RETRY_KEY}
    assert "`version` included" in RETRY_KEY


def test_every_rest_retry_key_says_a_retry_resends_the_committed_input(
    client: TestClient,
) -> None:
    found = retry_key_descriptions(client.get("/openapi.json").json()["components"]["schemas"])
    assert found
    assert set(found) == {RETRY_KEY}


# Option O1: a typed reorder, or a null that restates a default, replays.


async def test_o1_an_add_item_without_an_id_resent_reordered_replays(connect: Connect) -> None:
    """R1 inverted: one item, and the resend returns the first result."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("o1-c1")
        first = await agent.change(
            version, "k", {"action": "add_item", "data": {"kind": "task", "title": "Buy"}}
        )
        again = await agent.change(
            version, "k", {"action": "add_item", "data": {"title": "Buy", "kind": "task"}}
        )
        assert agent.answers[-1] == "ok"
        assert again == first
        assert [i["title"] for i in await agent.items()] == ["Buy"]


def test_o1_an_import_resent_reordered_replays(client: TestClient) -> None:
    """R4 inverted: one session, and the resend returns the first result."""
    body = {"content": guide().model_dump(mode="json"), "retry_key": "o1-c2-create"}
    sid = client.post(API, json=body, headers=ADA).json()["id"]
    package = client.get(f"{API}/{sid}/package", headers=ADA).json() | {"id": "O1-copy-0001"}
    first = client.post(f"{API}/import", json={"package": package, "retry_key": "k"}, headers=ADA)
    again = {key: package[key] for key in reversed(list(package))}
    resent = client.post(f"{API}/import", json={"package": again, "retry_key": "k"}, headers=ADA)
    assert (resent.status_code, resent.json()) == (200, first.json())
    listed = client.get(API, headers=ADA).json()["sessions"]
    assert [s["id"] for s in listed if s["id"].startswith("O1-")] == ["O1-copy-0001"]


@pytest.mark.parametrize("first_null", [True, False])
async def test_o1_a_link_with_and_without_an_explicit_null_is_one_request(
    connect: Connect, first_null: bool
) -> None:
    """R6 inverted: a defaulted field sent as null is the field left out; linked once."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.two_items(await agent.start("o1-i3"))
        link: Data = {"id": "A", "relation": "related", "target": "B"}
        nulled: Data = {**link, "position": None}
        first = await agent.change(
            version, "k", {"action": "link", "data": nulled if first_null else link}
        )
        again = await agent.change(
            version, "k", {"action": "link", "data": link if first_null else nulled}
        )
        assert agent.answers[-1] == "ok"
        assert again == first
        related = [i.get("related") for i in await agent.items() if i["id"] == "A"]
        assert related == [["B"]]


async def test_o1_a_task_toggle_with_and_without_a_null_line_is_one_request(
    connect: Connect,
) -> None:
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("o1-toggle")
        item: Data = {"id": "T1", "kind": "task", "title": "T", "body": "- [ ] a"}
        added = await agent.change(version, "add", {"action": "add_item", "data": item})
        version = int(str(added["version"]))
        toggle: Data = {"id": "T1", "index": 0}
        first = await agent.change(version, "k", {"action": "toggle_task", "data": toggle})
        again = await agent.change(
            version, "k", {"action": "toggle_task", "data": {**toggle, "line": None}}
        )
        assert agent.answers[-1] == "ok"
        assert again == first
        assert [i["body"] for i in await agent.items()] == ["- [x] a"]


async def test_o1_a_member_role_null_is_not_a_missing_role(connect: Connect) -> None:
    """Guard: ``role`` is required, and null removes the member; leaving it out is refused."""
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.start("o1-member")
        made = await agent.change(
            version, "add", {"action": "member", "data": {"id": "cleo.reviewer", "role": "reader"}}
        )
        version = int(str(made["version"]))
        removed = await agent.change(
            version, "k", {"action": "member", "data": {"id": "cleo.reviewer", "role": None}}
        )
        assert removed
        assert (
            await agent.change(version, "k", {"action": "member", "data": {"id": "cleo.reviewer"}})
            == {}
        )


def test_o1_the_served_texts_hold_a_retry_to_free_form_key_order_only() -> None:
    """Under O1 only a free-form value is compared as sent: the texts say no more than that."""
    text = recovery_text(RetryKeyReusedError("x"))
    assert text is not None
    for served in (RETRY_KEY, text):
        assert "free-form" in served
        assert "keys in the same order" not in served
        assert "item data and a package" not in served


async def test_o1_a_patch_item_resent_with_its_own_keys_swapped_replays_over_mcp(
    connect: Connect,
) -> None:
    async with connect(OWNER) as client:
        agent = Agent(client)
        version = await agent.two_items(await agent.start("o1-patch"))
        patch: Data = {"id": "A", "title": "Sell", "body": "B"}
        first = await agent.change(version, "k", {"action": "patch_item", "data": patch})
        swapped: Data = {"body": "B", "title": "Sell", "id": "A"}
        again = await agent.change(version, "k", {"action": "patch_item", "data": swapped})
        assert agent.answers[-1] == "ok"
        assert again == first
