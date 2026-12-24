"""MCP: a real FastMCP client over the app's streamable HTTP endpoint, authenticated by its header.

The client runs the worked example, retries a write, is refused a stale one, and a second agent
resumes from a cursor; REST and MCP agree on the same session.
"""

import json
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import NoReturn, get_args

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from structlog.testing import capture_logs

from review_sessions import observability
from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT
from review_sessions.modules.sessions.adapters import db as adapters_db
from review_sessions.modules.sessions.adapters.gateway import ImportInput
from review_sessions.modules.sessions.adapters.mcp import guarded as chain_guard
from review_sessions.modules.sessions.application.decisions import (
    SessionView,
)
from review_sessions.modules.sessions.application.service import MAX_CURSOR, Package, Service
from review_sessions.modules.sessions.domain.feedback import (
    FeedbackPage,
)
from review_sessions.modules.sessions.domain.models import Actor, Data, Page
from review_sessions.modules.sessions.ports.inbound import Sessions
from review_sessions.problem import RECOVERY
from tests.conftest import USER_CONTENT, app_settings, authorization, generic_failure
from tests.modules.sessions.conftest import (
    AGENT,
    EDITOR,
    OWNER,
    READER,
    REVIEWER,
    TOKEN,
    bearer,
    guide,
)
from tests.modules.sessions.round_trip import Body, round_trip
from tests.modules.sessions.test_rest import (
    ACTIONS,
    Http,
    corrupt_row,
    database_down,
    dotted_packages,
    identityless_package,
    missing_key,
    package_without_event_ids,
)

type Connect = Callable[[Actor | None], Client[StreamableHttpTransport]]
type ConnectHeaders = Callable[[dict[str, str]], Client[StreamableHttpTransport]]


@pytest.fixture
async def app(module: Module) -> AsyncIterator[FastAPI]:
    served = create_app(app_settings(), modules=(module,))
    async with served.router.lifespan_context(served):
        yield served


@pytest.fixture
def connect(connect_headers: ConnectHeaders) -> Connect:
    def client(actor: Actor | None) -> Client[StreamableHttpTransport]:
        headers = {"Authorization": authorization(TOKEN[actor.id])} if actor else {}
        return connect_headers(headers)

    return client


@pytest.fixture
def connect_headers(app: FastAPI) -> ConnectHeaders:
    """A client sending exactly these headers, for tests of who the caller is."""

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

    def client(headers: dict[str, str]) -> Client[StreamableHttpTransport]:
        transport = StreamableHttpTransport(
            "http://review.test/mcp", headers=headers, httpx_client_factory=factory
        )
        return Client(transport)

    return client


async def view(client: Client[StreamableHttpTransport], tool: str, args: Data) -> SessionView:
    result = await client.call_tool(tool, args)
    return SessionView.model_validate(result.structured_content)


async def feedback(client: Client[StreamableHttpTransport], sid: str, body: Data) -> SessionView:
    return await view(client, "sessions_record_feedback", {"sid": sid, "feedback": body})


@pytest.mark.anyio
async def test_discovery_lists_every_tool_and_changes_nothing(
    connect: Connect, module: Module
) -> None:
    async with connect(OWNER) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        routes = {r.name for r in module.router.routes if isinstance(r, APIRoute)}
        assert set(tools) == {f"sessions_{name}" for name in routes}
        reads = {n for n, t in tools.items() if t.annotations and t.annotations.read_only_hint}
        assert "sessions_get_session" in reads
        assert "sessions_record_feedback" not in reads
        listed = await client.call_tool("sessions_list_sessions", {})
        assert Page.model_validate(listed.structured_content).sessions == []


@pytest.mark.anyio
async def test_no_or_unknown_token_is_refused_with_the_next_step(connect: Connect) -> None:
    async with connect(None) as client:
        with pytest.raises(ToolError, match="Bearer"):
            await client.call_tool("sessions_list_sessions", {})


@pytest.mark.anyio
async def test_the_worked_example_over_mcp_with_a_retry_and_a_stale_write(
    connect: Connect,
) -> None:
    async with connect(OWNER) as ada, connect(REVIEWER) as cleo, connect(AGENT) as helper:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "mk"})
        sid, version = made.id, made.version
        for member, role in ((REVIEWER, "reviewer"), (AGENT, "editor")):
            command: Data = {"action": "member", "data": {"id": member.id, "role": role}}
            changed = await view(
                ada,
                "sessions_change_session",
                {"sid": sid, "version": version, "retry_key": member.id, "command": command},
            )
            version = changed.version
        publish: Data = {"sid": sid, "action": "publish", "version": version, "retry_key": "pub"}
        version = (await view(ada, "sessions_apply_action", publish)).version

        answer: Data = {
            "version": version,
            "retry_key": "a1",
            "revision": 1,
            "item_id": "Q1",
            "choice": "accept",
            "comment": "Hours are fine.",
        }
        first = await feedback(cleo, sid, answer)
        retried = await feedback(cleo, sid, answer)
        assert retried.version == first.version
        assert len(retried.feedback.events) == 2

        stale = answer | {"retry_key": "a2", "item_id": "Q2", "choice": "change"}
        with pytest.raises(ToolError, match="Version conflict") as refused:
            await feedback(cleo, sid, stale)
        assert "Next:" in str(refused.value)

        agent_answer = answer | {"version": first.version, "retry_key": "ag", "item_id": "Q2"}
        with pytest.raises(ToolError, match="Next: Send the same text as a comment"):
            await feedback(helper, sid, agent_answer)
        signoff: Data = {"version": first.version, "retry_key": "ag-sign", "revision": 1}
        with pytest.raises(ToolError, match="Next: Ask a human reviewer to sign"):
            await helper.call_tool("sessions_sign_revision", {"sid": sid, "signoff": signoff})

        read = await helper.call_tool("sessions_read_feedback", {"sid": sid, "cursor": 1})
        events = FeedbackPage.model_validate(read.structured_content).events
        assert [e.comment for e in events] == ["Hours are fine."]


@pytest.mark.anyio
async def test_rest_and_mcp_agree(connect: Connect, app: FastAPI) -> None:
    api = TestClient(app)
    body = {"content": guide().model_dump(mode="json"), "retry_key": "same"}
    rest = api.post("/api/sessions/v1", json=body, headers=bearer(OWNER)).json()
    async with connect(OWNER) as ada:
        over_mcp = await view(ada, "sessions_get_session", {"sid": rest["id"]})
    assert over_mcp.model_dump(mode="json") == rest


@pytest.mark.anyio
async def test_an_oversized_comment_is_an_explicit_error_never_truncated(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "big"})
        huge: Data = {"version": 1, "retry_key": "h", "revision": 1, "item_id": "Q1"}
        with pytest.raises(ToolError, match="50000") as refused:
            await feedback(ada, made.id, huge | {"comment": USER_CONTENT * 2_100})
    text = str(refused.value)
    assert "Invalid request: feedback.comment: " in text
    assert "Next: Fix the request as the detail says, then send it again." in text
    assert USER_CONTENT not in text


@pytest.mark.anyio
async def test_invalid_ids_and_action_names_are_explicit_tool_errors(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "bad"})
        bad_id = {"sid": "a b", "action": "publish", "version": 1, "retry_key": "k"}
        with pytest.raises(ToolError, match="Next:"):
            await ada.call_tool("sessions_apply_action", bad_id)
        long_action = {"sid": made.id, "action": "x" * 600, "version": 1, "retry_key": "k"}
        with pytest.raises(ToolError, match="Next:") as refused:
            await ada.call_tool("sessions_apply_action", long_action)
        assert "x" * 600 not in str(refused.value)
        with pytest.raises(ToolError, match="Next:"):
            await feedback(
                ada,
                "a b",
                {"version": 1, "retry_key": "k", "revision": 1, "item_id": "Q1", "comment": "x"},
            )


@pytest.mark.anyio
async def test_an_agent_owner_grants_a_human_reviewer_over_mcp(connect: Connect) -> None:
    async with connect(AGENT) as agent:
        content = guide().model_dump(mode="json")
        made = await view(agent, "sessions_create_session", {"content": content, "retry_key": "ag"})
        grant: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        args: Data = {"sid": made.id, "version": made.version, "retry_key": "g", "command": grant}
        granted = await view(agent, "sessions_change_session", args)
        assert granted.members[REVIEWER.id] == "reviewer"
        self_promotion: Data = {"action": "member", "data": {"id": AGENT.id, "role": "reviewer"}}
        args = {
            "sid": made.id,
            "version": granted.version,
            "retry_key": "s",
            "command": self_promotion,
        }
        with pytest.raises(ToolError, match="Next:"):
            await agent.call_tool("sessions_change_session", args)
        promote: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "owner"}}
        args = {"sid": made.id, "version": granted.version, "retry_key": "p", "command": promote}
        with pytest.raises(ToolError, match="Next:"):  # a reviewer is not promoted
            await agent.call_tool("sessions_change_session", args)


@pytest.mark.anyio
async def test_a_stranger_with_invalid_arguments_gets_the_401_step(connect: Connect) -> None:
    async with connect(None) as stranger:
        with pytest.raises(ToolError, match="Bearer") as refused:
            await stranger.call_tool("sessions_create_session", {"content": "not a draft"})
        assert "content" not in str(refused.value)


BACKLOG = SKILLS_ROOT / "review-start" / "examples" / "backlog-round-1.json"


async def structured(client: Client[StreamableHttpTransport], tool: str, args: Data) -> Data:
    result = await client.call_tool(tool, args)
    assert isinstance(result.structured_content, dict)
    return result.structured_content


@pytest.mark.anyio
async def test_the_backlog_example_runs_end_to_end_over_mcp(connect: Connect) -> None:
    example = json.loads(BACKLOG.read_text())
    async with connect(AGENT) as agent, connect(REVIEWER) as cleo, connect(OWNER) as ada:
        made = await view(
            agent, "sessions_create_session", {"content": example["content"], "retry_key": "b0"}
        )
        current = made
        steps = [("member", {"id": who, "role": role}) for who, role in example["grants"].items()]
        steps += [("add_item", item) for item in example["add_items"]]
        for n, (action, data) in enumerate(steps):
            command: Data = {"action": action, "data": data}
            args: Data = {
                "sid": made.id,
                "version": current.version,
                "retry_key": f"b{n + 1}",
                "command": command,
            }
            current = await view(agent, "sessions_change_session", args)
        publish: Data = {
            "sid": made.id,
            "action": "publish",
            "version": current.version,
            "retry_key": "pub",
        }
        current = await view(agent, "sessions_apply_action", publish)
        revision = await structured(cleo, "sessions_get_revision", {"sid": made.id, "number": 1})
        assert isinstance(revision["content"], dict)
        items = revision["content"]["items"]
        assert isinstance(items, list)
        assert len(items) == len(example["add_items"])
        before = await structured(cleo, "sessions_read_readiness", {"sid": made.id, "revision": 1})
        assert before["ready"] is False
        blockers = before["blockers"]
        assert isinstance(blockers, list)
        open_items = [
            b["item_id"] for b in blockers if isinstance(b, dict) and b["kind"] == "decision"
        ]
        assert open_items
        agent_choice: Data = {
            "version": current.version,
            "retry_key": "ag",
            "revision": 1,
            "item_id": open_items[0],
            "choice": "accept",
        }
        with pytest.raises(ToolError, match="Next:"):
            await feedback(agent, made.id, agent_choice)
        for item_id in open_items:
            body: Data = {
                "version": current.version,
                "retry_key": f"a-{item_id}",
                "revision": 1,
                "item_id": item_id,
                "choice": "accept",
            }
            current = await feedback(cleo, made.id, body)
        after = await structured(ada, "sessions_read_readiness", {"sid": made.id})
        assert isinstance(after["blockers"], list)
        assert all(isinstance(b, dict) and b["kind"] != "decision" for b in after["blockers"])
        package = await structured(ada, "sessions_export_package", {"sid": made.id})
        tampered = json.loads(json.dumps(package))
        tampered["feedback"]["events"][0]["seq"] = 7
        with pytest.raises(ToolError, match="nothing was imported"):
            await ada.call_tool(
                "sessions_import_package",
                {"package": tampered | {"id": "mcp-bad"}, "retry_key": "ib"},
            )
        copy = await view(
            ada,
            "sessions_import_package",
            {"package": package | {"id": "mcp-copy"}, "retry_key": "ig"},
        )
        assert copy.content == current.content


@pytest.mark.anyio
async def test_mcp_discovery_types_every_command(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        tools = {tool.name: tool for tool in await ada.list_tools()}
    schema = json.loads(json.dumps(tools["sessions_change_session"].input_schema))
    defs = schema.get("$defs", {})
    command = schema["properties"]["command"]
    command = defs[command["$ref"].rsplit("/", 1)[-1]] if "$ref" in command else command
    actions: set[str] = set()
    for alternative in command["oneOf"]:
        found = alternative
        if "$ref" in alternative:
            found = defs[alternative["$ref"].rsplit("/", 1)[-1]]
        assert found["examples"], found["description"]
        action = found["properties"]["action"]
        actions.update(action.get("enum", [action.get("const")]))
    assert actions == ACTIONS


@pytest.mark.anyio
async def test_a_database_failure_reaches_mcp_clients_as_a_generic_error(
    connect: Connect, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "create", database_down)
    async with connect(OWNER) as ada:
        with pytest.raises(ToolError) as failed:
            await ada.call_tool(
                "sessions_create_session",
                {"content": guide().model_dump(mode="json"), "retry_key": "x"},
            )
    for leak in ("INSERT", "session_snapshots", "leaky-sid-42", "sqlalche.me", "relation"):
        assert leak not in str(failed.value)
    generic_failure(str(failed.value))


@pytest.mark.anyio
async def test_the_configured_log_pipeline_keeps_mcp_tokens_and_content_out(
    connect: Connect,
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Over the real JSON pipeline, a failing tool logs its error id, never what its frames held."""
    monkeypatch.setattr(service, "create", database_down)
    observability.configure(service="review-sessions-test", json=True)
    content = guide().model_dump(mode="json") | {"title": USER_CONTENT}
    async with connect(OWNER) as ada:
        with pytest.raises(ToolError) as failed:
            await ada.call_tool("sessions_create_session", {"content": content, "retry_key": "x"})
    error_id = generic_failure(str(failed.value))
    written = "".join(capfd.readouterr())
    assert f'"error_id": "{error_id}"' in written
    for secret in (TOKEN[OWNER.id], USER_CONTENT, "leaky-sid-42", "does not exist"):
        assert secret not in written


@pytest.mark.anyio
async def test_items_search_over_mcp_matches_rest(connect: Connect, app: FastAPI) -> None:
    example = json.loads(BACKLOG.read_text())
    async with connect(AGENT) as agent:
        content: Data = {"content": example["content"], "retry_key": "q0"}
        current = await view(agent, "sessions_create_session", content)
        sid = current.id
        grant: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        commands = [grant, *({"action": "add_item", "data": item} for item in example["add_items"])]
        for n, command in enumerate(commands):
            args: Data = {
                "sid": sid,
                "version": current.version,
                "retry_key": f"q{n + 1}",
                "command": command,
            }
            current = await view(agent, "sessions_change_session", args)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://review.test", timeout=httpx2.Timeout(10)
    ) as http:
        reply = await http.get(
            f"/api/sessions/v1/{sid}/items",
            params={"label": "audio-guide"},
            headers=bearer(REVIEWER),
        )
    over_rest = reply.json()
    assert over_rest["total"] >= 1
    async with connect(REVIEWER) as cleo:
        found: Data = {"sid": sid, "query": {"label": "audio-guide"}}
        assert await structured(cleo, "sessions_search_items", found) == over_rest
        with pytest.raises(ToolError, match="limit"):  # fastmcp's own argument validation
            await cleo.call_tool("sessions_search_items", {"sid": sid, "limit": 0})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "extra"),
    [
        ("sessions_get_session", {}),
        ("sessions_read_feedback", {}),
        ("sessions_read_history", {}),
        ("sessions_read_impacts", {}),
        ("sessions_read_readiness", {}),
        ("sessions_search_items", {}),
        ("sessions_export_package", {}),
        ("sessions_get_revision", {"number": 1}),
        ("sessions_get_record", {"record_id": "Q1"}),
    ],
)
async def test_every_read_tool_refuses_a_nul_id(connect: Connect, tool: str, extra: Data) -> None:
    async with connect(OWNER) as ada:
        with pytest.raises(ToolError, match="Next:"):
            await ada.call_tool(tool, {"sid": "a\x00b", **extra})


@pytest.mark.anyio
@pytest.mark.parametrize("fault", [corrupt_row, missing_key])
async def test_a_fault_inside_a_use_case_is_the_logged_generic_mcp_error(
    connect: Connect, service: Service, monkeypatch: pytest.MonkeyPatch, fault: object
) -> None:
    monkeypatch.setattr(service, "get", fault)
    with capture_logs() as logged:
        async with connect(OWNER) as ada:
            with pytest.raises(ToolError) as failed:
                await ada.call_tool("sessions_get_session", {"sid": "museum"})
    error_id = generic_failure(str(failed.value))
    (entry,) = [e for e in logged if e.get("error_id") == error_id]
    assert entry["interface"] == "mcp"
    assert "stored-row-secret" not in str(logged) + str(failed.value)


async def _fails() -> NoReturn:
    marker = "frame-only-value"
    raise KeyError(marker)


@pytest.mark.anyio
async def test_a_tool_failure_carries_no_exception_chain() -> None:
    """The ToolError has no cause or context, so no renderer can reach the original frames."""
    with capture_logs(), pytest.raises(ToolError) as failed:
        await chain_guard(_fails(), "sessions")
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None
    assert "frame-only-value" not in str(failed.value)


@pytest.mark.anyio
async def test_every_description_names_the_current_package_schema_version(
    connect: Connect, app: FastAPI
) -> None:
    """Docstrings cannot interpolate the constant, so this test holds them to it."""
    (current,) = get_args(Package.model_fields["schema_version"].annotation)
    async with connect(OWNER) as client:
        texts = [tool.description or "" for tool in await client.list_tools()]
    texts.append(json.dumps(app.openapi()))
    named = {int(n) for text in texts for n in re.findall(r"schema(?:_version|\s+v)\s*(\d+)", text)}
    assert named == {current}


@pytest.mark.anyio
async def test_mcp_import_keeps_what_was_sent(connect: Connect) -> None:
    """No identity is invented for an item, and an identical retry is the same import."""
    async with connect(OWNER) as ada:
        with pytest.raises(ToolError, match="must carry their id, created_at and updated_at"):
            await ada.call_tool(
                "sessions_import_package",
                {"package": identityless_package(), "retry_key": "mcp-no-identity"},
            )
        (example,) = ImportInput.model_json_schema()["examples"]
        first = await view(ada, "sessions_import_package", example)
        again = await view(ada, "sessions_import_package", example)
    assert (again.id, again.version) == (first.id, first.version)


@pytest.mark.anyio
async def test_mcp_import_retry_fingerprints_what_was_sent(connect: Connect, app: FastAPI) -> None:
    http = Http(TestClient(app))  # the app's lifespan is already running
    http.create()
    http.change("member", {"id": REVIEWER.id, "role": "reviewer"})
    http.action("publish")
    package = package_without_event_ids(http)
    body: Data = {"package": package | {"id": "mcp-no-event-ids"}, "retry_key": "mcp-same"}
    async with connect(OWNER) as ada:
        first = await view(ada, "sessions_import_package", body)
        again = await view(ada, "sessions_import_package", body)
    assert (again.id, again.version) == (first.id, first.version)


@pytest.mark.anyio
async def test_mcp_refuses_dot_segment_ids(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "dots"},
        )
        for dots in (".", ".."):
            with pytest.raises(ToolError, match=r"cannot be \. or \.\."):
                await ada.call_tool("sessions_get_session", {"sid": dots})
            with pytest.raises(ToolError, match=r"cannot be \. or \.\."):
                await ada.call_tool("sessions_get_record", {"sid": made.id, "record_id": dots})
        for case, package in dotted_packages():
            with pytest.raises(ToolError, match="Invalid request"):
                await ada.call_tool(
                    "sessions_import_package", {"package": package, "retry_key": f"m-{case}"}
                )


@pytest.mark.anyio
async def test_mcp_conflicts_name_their_own_next_step(connect: Connect) -> None:
    async with connect(OWNER) as ada, connect(REVIEWER) as cleo:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "c"})
        command: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        version = (
            await view(
                ada,
                "sessions_change_session",
                {"sid": made.id, "version": made.version, "retry_key": "m", "command": command},
            )
        ).version
        publish: Data = {"sid": made.id, "action": "publish", "version": version, "retry_key": "p"}
        version = (await view(ada, "sessions_apply_action", publish)).version
        for item_id in ("Q1", "Q2"):
            answer: Data = {
                "version": version,
                "retry_key": item_id,
                "revision": 1,
                "item_id": item_id,
                "choice": "accept",
            }
            version = (await feedback(cleo, made.id, answer)).version
        signoff: Data = {"version": version, "retry_key": "s1", "revision": 1}
        version = (
            await view(cleo, "sessions_sign_revision", {"sid": made.id, "signoff": signoff})
        ).version
        again = signoff | {"version": version, "retry_key": "s2"}
        with pytest.raises(ToolError, match="Next: Nothing to do: your signature stands"):
            await cleo.call_tool("sessions_sign_revision", {"sid": made.id, "signoff": again})
        closed: Data = {
            "version": version,
            "retry_key": "late",
            "revision": 2,
            "item_id": "Q1",
            "comment": "Later.",
        }
        with pytest.raises(ToolError, match="Next: Reload the session and act on its latest"):
            await feedback(cleo, made.id, closed)


@pytest.mark.anyio
async def test_mcp_import_collision_names_its_own_next_step(connect: Connect) -> None:
    (example,) = ImportInput.model_json_schema()["examples"]
    async with connect(OWNER) as ada:
        await view(ada, "sessions_import_package", example)
        again = example | {"retry_key": "another-import"}
        with pytest.raises(
            ToolError,
            match="Next: A session with this ID already exists",
        ):
            await ada.call_tool("sessions_import_package", again)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("sessions_get_revision", {"number": 0}),
        ("sessions_get_record", {"record_id": "Q1", "revision": 0}),
        ("sessions_read_impacts", {"revision": 0}),
        ("sessions_read_readiness", {"revision": 0}),
        ("sessions_export_handover", {"revision": 0}),
        ("sessions_get_revision", {"number": 10**20}),
        ("sessions_read_history", {"cursor": 10**20}),
        ("sessions_apply_action", {"action": "publish", "version": 10**20, "retry_key": "h"}),
    ],
)
async def test_mcp_revision_numbers_start_at_one(connect: Connect, tool: str, args: Data) -> None:
    """As on REST, revision 0 or a number past MAX_COUNT is the caller's input error."""
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "r0"},
        )
        with pytest.raises(ToolError, match="Invalid request"):
            await ada.call_tool(tool, {"sid": made.id} | args)


@pytest.mark.anyio
async def test_mcp_dismisses_a_kept_change_once(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "d"},
        )
        command: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        changed = await view(
            ada,
            "sessions_change_session",
            {"sid": made.id, "version": made.version, "retry_key": "d1", "command": command},
        )
        assert changed.version == made.version + 1
        with pytest.raises(ToolError, match="Version conflict"):
            await ada.call_tool(
                "sessions_change_session",
                {"sid": made.id, "version": made.version, "retry_key": "d2", "command": command},
            )
        listed = await ada.call_tool("sessions_list_recoveries", {"sid": made.id})
        assert isinstance(listed.structured_content, dict)
        (kept,) = listed.structured_content["recoveries"]
        args = {"sid": made.id, "recovery_id": kept["id"]}
        await ada.call_tool("sessions_dismiss_recovery", args)
        with pytest.raises(ToolError, match="Unknown recovery"):
            await ada.call_tool("sessions_dismiss_recovery", args)


def test_a_lone_surrogate_cannot_reach_an_mcp_tool(client: TestClient) -> None:
    """MCP's JSON parser refuses a lone \\ud800 escape, so no tool ever sees one."""
    raw = (
        '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion":'
        ' "2025-06-18", "capabilities": {}, "clientInfo": {"name": "a\\ud800", "version": "1"}}}'
    )
    reply = client.post(
        "/mcp",
        content=raw.encode(),
        headers={
            "Authorization": authorization(TOKEN[OWNER.id]),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert reply.status_code == 400
    assert "Parse error" in reply.text


@pytest.mark.anyio
async def test_mcp_stale_write_reapplied_under_its_key_settles(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "k"},
        )
        grant: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        reader: Data = {"action": "member", "data": {"id": READER.id, "role": "reader"}}
        first = await view(
            ada,
            "sessions_change_session",
            {"sid": made.id, "version": made.version, "retry_key": "g1", "command": grant},
        )
        late: Data = {
            "sid": made.id,
            "version": made.version,
            "retry_key": "same",
            "command": reader,
        }
        with pytest.raises(ToolError, match="Version conflict"):
            await ada.call_tool("sessions_change_session", late)
        kept = await ada.call_tool("sessions_list_recoveries", {"sid": made.id})
        assert isinstance(kept.structured_content, dict)
        assert len(kept.structured_content["recoveries"]) == 1
        applied = await view(ada, "sessions_change_session", late | {"version": first.version})
        again = await view(ada, "sessions_change_session", late | {"version": first.version})
        assert applied.version == again.version == first.version + 1
        assert applied.members[READER.id] == "reader"
        settled = await ada.call_tool("sessions_list_recoveries", {"sid": made.id})
        assert isinstance(settled.structured_content, dict)
        assert settled.structured_content["recoveries"] == []


def rpc(client: TestClient, tool: str, arguments: str) -> dict[str, object]:
    """One raw JSON-RPC tools/call, with ``arguments`` as JSON text sent as written."""
    raw = (
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call",'
        f' "params": {{"name": "{tool}", "arguments": {arguments}}}}}'
    )
    reply = client.post(
        "/mcp",
        content=raw.encode(),
        headers={
            "Authorization": authorization(TOKEN[OWNER.id]),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert isinstance(body, dict)
    result = body["result"]
    assert isinstance(result, dict)
    return result


def test_a_non_finite_number_in_custom_is_refused_over_mcp(client: TestClient) -> None:
    """JSON can spell a number past a double (1e400): the tool refuses it and stores nothing."""
    content = json.dumps(guide().model_dump(mode="json"))
    made = rpc(client, "sessions_create_session", f'{{"content": {content}, "retry_key": "m"}}')
    session = made["structuredContent"]
    assert isinstance(session, dict)
    data = '{"id": "T1", "kind": "task", "title": "Lift", "custom": {"x": 1e400}}'
    refused = rpc(
        client,
        "sessions_change_session",
        f'{{"sid": "{session["id"]}", "version": {session["version"]}, "retry_key": "inf",'
        f' "command": {{"action": "add_item", "data": {data}}}}}',
    )
    assert refused["isError"] is True
    (text,) = refused["content"]  # pyrefly: ignore[not-iterable] JSON-RPC result
    assert isinstance(text, dict)
    assert "custom.dict.x.float: Input should be a finite number. Next: Fix the request" in str(
        text["text"]
    )
    read = rpc(client, "sessions_get_session", f'{{"sid": "{session["id"]}"}}')
    stored = read["structuredContent"]
    assert isinstance(stored, dict)
    assert stored["version"] == session["version"]


def argument_names(schema: dict[str, object]) -> set[str]:
    """A tool's argument names, and those of a body object it takes (inline or by ``$ref``)."""
    properties = schema.get("properties", {})
    definitions = schema.get("$defs", {})
    assert isinstance(properties, dict)
    assert isinstance(definitions, dict)
    names = set(properties)
    if "retry_key" in names:
        return names  # the write's own arguments; a package's fields are data, not arguments
    for value in properties.values():
        ref = value.get("$ref", "") if isinstance(value, dict) else ""
        body = definitions.get(str(ref).rsplit("/", 1)[-1], {}) if ref else value
        nested = body.get("properties", {}) if isinstance(body, dict) else {}
        names |= set(nested) if isinstance(nested, dict) else set()
    return names


@pytest.mark.anyio
async def test_each_write_tool_takes_the_arguments_the_module_docstring_says(
    connect: Connect,
) -> None:
    """Existing-session writes: version and retry_key; create and import: retry_key only;
    dismissing a recovery: neither."""
    async with connect(OWNER) as client:
        tools = await client.list_tools()
    writes = {
        t.name: argument_names(t.input_schema) & {"version", "retry_key"}
        for t in tools
        if not (t.annotations and t.annotations.read_only_hint)
    }
    keyed_only = {"sessions_create_session", "sessions_import_package"}
    assert {n for n, taken in writes.items() if taken == {"retry_key"}} == keyed_only
    assert {n for n, taken in writes.items() if not taken} == {"sessions_dismiss_recovery"}
    rest = set(writes) - keyed_only - {"sessions_dismiss_recovery"}
    assert rest
    assert all(writes[n] == {"version", "retry_key"} for n in rest)


@pytest.mark.anyio
async def test_a_human_editors_choice_is_refused_and_an_owners_is_recorded(
    connect: Connect,
) -> None:
    async with connect(OWNER) as ada, connect(EDITOR) as finn:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "ed"})
        command: Data = {"action": "member", "data": {"id": EDITOR.id, "role": "editor"}}
        args: Data = {"sid": made.id, "version": made.version, "retry_key": "g", "command": command}
        version = (await view(ada, "sessions_change_session", args)).version
        publish: Data = {"sid": made.id, "action": "publish", "version": version, "retry_key": "p"}
        version = (await view(ada, "sessions_apply_action", publish)).version
        answer: Data = {"version": version, "retry_key": "c", "revision": 1, "item_id": "Q1"}
        with pytest.raises(ToolError, match="Only a human owner or reviewer records a decision"):
            await feedback(finn, made.id, answer | {"choice": "accept"})
        after = await view(ada, "sessions_get_session", {"sid": made.id})
        assert (after.version, after.feedback.events) == (version, [])
        recorded = await feedback(ada, made.id, answer | {"retry_key": "o", "choice": "accept"})
        assert [(e.actor.id, e.choice) for e in recorded.feedback.events] == [(OWNER.id, "accept")]
        impacts = await structured(ada, "sessions_read_impacts", {"sid": made.id})
        items = impacts["items"]
        assert isinstance(items, list)
        assert {i["item_id"]: i["status"] for i in items if isinstance(i, dict)}["Q1"] == "current"


@pytest.mark.anyio
async def test_the_museum_round_trips_over_mcp_alone(connect: Connect) -> None:
    """Draft, edit, impacts, export and a clean import, all over MCP: no field is lost."""
    async with connect(OWNER) as ada, connect(REVIEWER) as cleo:
        clients = {"ada": ada, "cleo": cleo}

        async def send(who: str, operation: str, body: Body) -> Body:
            return await structured(clients[who], f"sessions_{operation}", body)

        await round_trip(send)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "args", "named"),
    [
        ("sessions_get_session", {"sid": "a b"}, "sid"),
        ("sessions_get_record", {"sid": "s1", "record_id": "a b"}, "record_id"),
        ("sessions_dismiss_recovery", {"sid": "s1", "recovery_id": "a b"}, "recovery_id"),
    ],
)
async def test_a_malformed_id_argument_is_named_in_the_refusal(
    connect: Connect, tool: str, args: Data, named: str
) -> None:
    async with connect(OWNER) as ada:
        with pytest.raises(ToolError, match=f"^Invalid request: {named}: ") as refused:
            await ada.call_tool(tool, args)
    assert "body" not in str(refused.value)


@pytest.mark.anyio
async def test_an_unknown_token_gets_the_401_next_step(connect_headers: ConnectHeaders) -> None:
    async with connect_headers({"Authorization": authorization("not-a-known-token")}) as client:
        with pytest.raises(ToolError, match="Bearer") as refused:
            await client.call_tool("sessions_list_sessions", {})
    assert str(refused.value).endswith(f"Next: {RECOVERY[401]}")


CLAIMS = {
    "X-Actor": REVIEWER.id,
    "X-User": REVIEWER.id,
    "X-Forwarded-User": REVIEWER.id,
    "X-Remote-User": REVIEWER.id,
}


@pytest.mark.anyio
async def test_only_the_token_names_the_caller_over_mcp(
    connect_headers: ConnectHeaders, connect: Connect
) -> None:
    """Identity-claiming headers and an extra actor argument record nothing as the claimant."""
    bearer_only = {"Authorization": authorization(TOKEN[OWNER.id])}
    async with connect_headers(bearer_only | CLAIMS) as ada:
        content = guide().model_dump(mode="json")
        made = await view(ada, "sessions_create_session", {"content": content, "retry_key": "id"})
        assert made.actor == OWNER
        assert made.members == {OWNER.id: "owner"}
        command: Data = {"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}
        args: Data = {"sid": made.id, "version": made.version, "retry_key": "g", "command": command}
        version = (await view(ada, "sessions_change_session", args)).version
        publish: Data = {"sid": made.id, "action": "publish", "version": version, "retry_key": "p"}
        version = (await view(ada, "sessions_apply_action", publish)).version
        claimed: Data = {"id": REVIEWER.id, "kind": "human"}
        with pytest.raises(ToolError):
            await ada.call_tool("sessions_get_session", {"sid": made.id, "actor": claimed})
        answer: Data = {"version": version, "retry_key": "c", "revision": 1, "item_id": "Q1"}
        with pytest.raises(ToolError):
            await ada.call_tool(
                "sessions_record_feedback",
                {"sid": made.id, "feedback": answer | {"comment": "Mine.", "actor": claimed}},
            )
        with pytest.raises(ToolError):
            await ada.call_tool(
                "sessions_record_feedback",
                {"sid": made.id, "feedback": answer | {"comment": "Mine."}, "actor": claimed},
            )
        after = await view(ada, "sessions_get_session", {"sid": made.id})
        assert (after.version, after.feedback.events) == (version, [])
        written = await feedback(ada, made.id, answer | {"comment": "Mine."})
        assert [e.actor for e in written.feedback.events] == [OWNER]
    async with connect(REVIEWER) as cleo:
        seen = await view(cleo, "sessions_get_session", {"sid": made.id})
        assert all(e.actor != REVIEWER for e in seen.feedback.events)


@pytest.mark.anyio
async def test_every_paged_tool_publishes_the_cursor_bound(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        tools = await ada.list_tools()
    bounds = {
        t.name: t.input_schema["properties"]["cursor"].get("maximum")
        for t in tools
        if "cursor" in t.input_schema.get("properties", {})
    }
    assert len(bounds) >= 4, bounds
    assert bounds == dict.fromkeys(bounds, MAX_CURSOR)


@pytest.mark.anyio
async def test_the_list_cursor_bound_is_published_and_named_over_mcp(connect: Connect) -> None:
    async with connect(OWNER) as ada:
        tools = {t.name: t for t in await ada.list_tools()}
        published = tools["sessions_list_sessions"].input_schema["properties"]["cursor"]
        assert published["maximum"] == MAX_CURSOR
        with pytest.raises(ToolError, match="cursor") as refused:
            await ada.call_tool("sessions_list_sessions", {"cursor": MAX_CURSOR + 1})
    assert f"{MAX_CURSOR}" in str(refused.value)


@pytest.mark.anyio
async def test_no_route_or_tool_reads_a_stored_version(connect: Connect, app: FastAPI) -> None:
    """The port has ``at_version``; no registered REST path or MCP tool reads a stored version.

    Checked from what is registered: each REST route's path (its segments and path parameters)
    and name, and each MCP tool's name, must not name a version. Query and body parameters are
    not matched (every write names the version it read). It cannot catch a route or tool under a
    neutral name that returns a stored version through another call; the source check below
    covers a call to ``at_version`` itself from any adapter but storage.
    """
    assert callable(getattr(Sessions, "at_version", None))
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    assert routes
    versioned = re.compile(r"version", re.IGNORECASE)
    assert [r.path for r in routes if versioned.search(r.path)] == []
    assert [r.name for r in routes if versioned.search(r.name)] == []
    async with connect(OWNER) as client:
        tools = [tool.name for tool in await client.list_tools()]
    assert tools
    assert [name for name in tools if versioned.search(name)] == []
    adapters = Path(adapters_db.__file__).parent
    calling = [
        path.name
        for path in sorted(adapters.glob("*.py"))
        if path.name != "db.py" and ".at_version(" in path.read_text(encoding="utf-8")
    ]
    assert calling == []
    documented = " ".join((adapters.parent / "MODULE.md").read_text(encoding="utf-8").split())
    assert "`at_version`" in documented
    assert "no REST route and no MCP tool serves it" in documented


@pytest.mark.anyio
async def test_mcp_resends_replay_and_a_reordered_one_is_a_reused_key(connect: Connect) -> None:
    """Over MCP as over REST: an honest resend replays; reordered free-form keys are reused."""
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "mk"},
        )
        data: Data = {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}}
        call: Data = {
            "sid": made.id,
            "version": made.version,
            "retry_key": "order",
            "command": {"action": "add_item", "data": data},
        }
        first = await view(ada, "sessions_change_session", call)
        assert await view(ada, "sessions_change_session", call) == first
        reordered = {**data, "custom": {"b": 2, "a": 1}}
        with pytest.raises(ToolError, match="Retry key was used with different input"):
            await ada.call_tool(
                "sessions_change_session",
                call | {"command": {"action": "add_item", "data": reordered}},
            )


@pytest.mark.anyio
async def test_mcp_a_typed_command_resent_with_its_keys_reordered_replays(connect: Connect) -> None:
    """Over MCP the arguments and a parsed command's ``data`` are typed: order is not input."""
    async with connect(OWNER) as ada:
        made = await view(
            ada,
            "sessions_create_session",
            {"content": guide().model_dump(mode="json"), "retry_key": "typed"},
        )
        call: Data = {
            "sid": made.id,
            "version": made.version,
            "retry_key": "member-order",
            "command": {"action": "member", "data": {"id": "dev.reader", "role": "reader"}},
        }
        first = await view(ada, "sessions_change_session", call)
        swapped: Data = {
            "command": {"data": {"role": "reader", "id": "dev.reader"}, "action": "member"},
            "retry_key": "member-order",
            "version": made.version,
            "sid": made.id,
        }
        assert await view(ada, "sessions_change_session", swapped) == first
