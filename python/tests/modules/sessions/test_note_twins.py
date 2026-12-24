"""Another member cannot tell, from any response, that someone wrote private notes.

Two sessions run the same shared writes on fresh stores; in one, the reviewer also adds,
edits and archives a private note between them. Every read the owner makes, over REST and
over MCP, must then be identical, byte for byte once random event ids are numbered by first
appearance: no timestamp, ordering, count, version or history entry may differ.
"""

import json
import re
from uuid import UUID

import httpx2
import pytest
from fastapi import FastAPI
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import JsonValue

from review_sessions.main import create_app
from review_sessions.modules.sessions.application import service as service_module
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.module import build_module
from tests.conftest import FixedClock, app_settings, authorization
from tests.modules.sessions.conftest import OWNER, PEOPLE, REVIEWER, TOKEN, bearer, guide
from tests.modules.sessions.fakes import MemorySessions

pytestmark = pytest.mark.anyio

API = "/api/sessions/v1"
RANDOM_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
REST_READS = (
    "",
    "/feedback",
    "/feedback?scope=private",
    "/feedback?item_id=Q2",
    "/history",
    "/package",
    "/revisions/1",
    "/records/Q2",
    "/impacts",
    "/items",
    "/readiness",
    "/recoveries",
    "/export?format=json",
    "/export?format=html",
)
MCP_READS: tuple[tuple[str, dict[str, JsonValue]], ...] = (
    ("get_session", {}),
    ("read_feedback", {}),
    ("read_feedback", {"scope": "private"}),
    ("read_feedback", {"item_id": "Q2"}),
    ("read_history", {}),
    ("export_package", {}),
    ("get_revision", {"number": 1}),
    ("get_record", {"record_id": "Q2"}),
    ("read_impacts", {}),
    ("search_items", {}),
    ("read_readiness", {}),
    ("list_recoveries", {}),
    ("export_handover", {}),
    ("list_sessions", {}),
)


def numbered(text: str) -> str:
    """Random event ids replaced by their order of first appearance."""
    seen: dict[str, str] = {}
    return RANDOM_ID.sub(lambda m: seen.setdefault(m[0], f"<id{len(seen)}>"), text)


class Twin:
    def __init__(self, http: httpx2.AsyncClient) -> None:
        self.http = http
        self.sid = ""
        self.version = 0
        self.keys = 0

    def key(self) -> str:
        self.keys += 1
        return f"k{self.keys}"

    async def post(self, path: str, body: dict[str, JsonValue], who: dict[str, str]) -> None:
        reply = await self.http.post(f"{API}{path}", json=body, headers=who)
        assert reply.status_code < 300, reply.text
        view = reply.json()
        self.sid, self.version = view["id"], view["version"]

    async def write(self, path: str, body: dict[str, JsonValue], who: dict[str, str]) -> None:
        await self.post(path, {"version": self.version, "retry_key": self.key(), **body}, who)

    async def feedback(self, who: dict[str, str], **fields: JsonValue) -> None:
        await self.write(f"/{self.sid}/feedback", {"revision": 1, **fields}, who)


async def owner_reads(*, with_notes: bool) -> tuple[dict[str, str], list[JsonValue]]:
    """Run the shared writes (and the notes, if asked); return every read the owner makes."""
    service = Service(repo=MemorySessions(), clock=FixedClock(), people=PEOPLE)
    app = create_app(
        app_settings(), modules=(build_module(app_settings().token_actors(), service),)
    )
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://review.test", timeout=httpx2.Timeout(10)
        ) as http:
            twin = Twin(http)
            owner, reviewer = bearer(OWNER), bearer(REVIEWER)
            content = guide().model_dump(mode="json")
            await twin.post("", {"content": content, "retry_key": "create"}, owner)
            role: dict[str, JsonValue] = {"id": REVIEWER.id, "role": "reviewer"}
            member: dict[str, JsonValue] = {"action": "member", "data": role}
            await twin.write(f"/{twin.sid}/change", {"command": member}, owner)
            await twin.write(f"/{twin.sid}/publish", {"data": {}}, owner)
            await twin.feedback(reviewer, item_id="Q1", choice="accept", comment="Fine.")
            if with_notes:
                await twin.feedback(reviewer, item_id="Q2", comment="Mine alone.", private=True)
                notes = await http.get(f"{API}/{twin.sid}/feedback?scope=private", headers=reviewer)
                (note,) = notes.json()["events"]
                cid = note["comment_id"]
                edit = {"action": "edit", "comment": "Still mine.", "comment_id": cid}
                await twin.feedback(reviewer, item_id="Q2", notes_seq=1, **edit)
                await twin.feedback(
                    reviewer, item_id="Q2", action="archive", comment_id=cid, notes_seq=2
                )
            await twin.feedback(reviewer, item_id="Q2", comment="Which stairs?")
            rest = {
                path: f"{reply.status_code} {reply.headers.get('content-type')} {reply.text}"
                for path in REST_READS
                if (reply := await http.get(f"{API}/{twin.sid}{path}", headers=owner))
            }
            mcp = await mcp_reads(app, twin.sid)
    return rest, mcp


async def mcp_reads(app: FastAPI, sid: str) -> list[JsonValue]:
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
            timeout=timeout or httpx2.Timeout(10),
            auth=auth,
            follow_redirects=follow_redirects,
        )

    transport = StreamableHttpTransport(
        "http://review.test/mcp",
        headers={"Authorization": authorization(TOKEN[OWNER.id])},
        httpx_client_factory=factory,
    )
    found: list[JsonValue] = []
    async with Client(transport) as owner:
        for tool, args in MCP_READS:
            call = args if tool == "list_sessions" else {"sid": sid, **args}
            result = await owner.call_tool(f"sessions_{tool}", call)
            found.append(json.loads(json.dumps(result.structured_content)))
    return found


async def test_no_response_shows_another_members_private_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A create takes a random ID: both twins take this one, so digests over it agree too.
    monkeypatch.setattr(
        service_module, "uuid4", lambda: UUID("00000000-0000-4000-8000-000000000001")
    )
    quiet = await owner_reads(with_notes=False)
    noted = await owner_reads(with_notes=True)
    assert numbered(json.dumps(noted, sort_keys=True)) == numbered(
        json.dumps(quiet, sort_keys=True)
    )
    assert "Mine alone." not in json.dumps(noted)
    assert len(quiet[0]) == len(REST_READS)
    assert len(quiet[1]) == len(MCP_READS)
