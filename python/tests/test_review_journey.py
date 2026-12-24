"""The cross-client journey (issue 12): two full review rounds on one session, switching clients.

Ada (owner) drives REST, Cleo (reviewer) drives MCP, and the drafting agent edits over MCP. Between
the rounds the service restarts over the same store, a write is retried and a stale one refused.
Round 2 changes only the route card, so only that answer needs review again; the hours answer
stays current. Revision 2 is signed, exported as HTML and JSON, and packaged into a clean session.
docs/review-walkthrough.md walks the same steps by hand; the web client's half is
web/src/modules/sessions/ui/reviewJourney.test.tsx.
"""

import json
import re
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.demo_tokens import PEOPLE as DEMO_PEOPLE
from review_sessions.main import create_app
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.application.decisions import (
    SessionView,
)
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.decisions import (
    Impacts,
    Readiness,
)
from review_sessions.modules.sessions.domain.feedback import (
    FeedbackPage,
)
from review_sessions.modules.sessions.domain.models import Actor, Content, Data, Item
from review_sessions.modules.sessions.module import build_module
from review_sessions.modules.sessions.ports.outbound import Repository
from tests.conftest import TOKENS, FixedClock, app_settings
from tests.modules.sessions.conftest import (
    AGENT,
    OWNER,
    PEOPLE,
    READER,
    REVIEWER,
    TOKEN,
)
from tests.modules.sessions.fakes import MemorySessions

API = "/api/sessions/v1"
BASE = "http://review.test"
ROUTE_R1 = "Take the stairs to level two and turn left. A map is available at the desk."
ROUTE_R2 = (
    "Take the lift beside the desk to level two and turn left. A map is available at the desk."
)


def museum(route: str = ROUTE_R1) -> Data:
    """The fictional museum visitor guide: a route card, an hours card and their evidence."""
    return {
        "title": "Visitor guide",
        "cards": [
            {
                "id": "Q1",
                "title": "How should the guide direct visitors to the gallery?",
                "body": route,
                "recommendation": "Lead with walking directions; offer the map as a backup.",
                "evidence": ["E1"],
            },
            {
                "id": "Q2",
                "title": "Where should visitors check opening hours?",
                "body": "Check the entrance board for today's opening hours.",
                "recommendation": "Refer to the entrance board to avoid outdated times.",
                "evidence": ["E2"],
            },
        ],
        "references": [
            {"id": "E1", "title": "Guide draft", "version": "1", "locator": "guide/draft.md"},
            {"id": "E2", "title": "Visitor policy", "version": "2", "locator": "policy/hours.md"},
        ],
    }


EXAMPLES = Path(__file__).parents[2] / "docs" / "examples"


@pytest.mark.parametrize(("name", "route"), [("r1", ROUTE_R1), ("r2", ROUTE_R2)])
def test_the_walkthrough_examples_are_the_journey_content(name: str, route: str) -> None:
    """docs/review-walkthrough.md sends these files; they must be what the journey sends."""
    assert json.loads((EXAMPLES / f"visitor-guide-{name}.json").read_text()) == museum(route)


def test_every_person_in_the_walkthrough_has_a_demo_token() -> None:
    """Anyone the walkthrough grants a role, or asks a reader to act as, has a demo token."""
    text = (EXAMPLES.parent / "review-walkthrough.md").read_text()
    demo = {name for name, _ in DEMO_PEOPLE}
    granted = set(re.findall(r'"action": "member", "data": \{"id": "([\w-]+)"', text))
    assert granted, "the walkthrough grants roles with member commands"
    assert granted <= demo
    # People who exist only in the test suite's tokens must not appear at all.
    test_only = {actor.id.split(".")[0] for actor in TOKEN_ACTORS} - demo
    assert test_only, "the test suite has people without a demo token"
    words = set(re.findall(r"[a-z][\w-]*", text))
    assert not test_only & words


TOKEN_ACTORS = list(TOKENS.values())

type Mcp = Client[StreamableHttpTransport]


class Running:
    """One running service over a store that outlives it, so a restart keeps every session."""

    def __init__(self, store: Repository) -> None:
        # The same trusted directory production wires: it says who is human.
        service = Service(repo=store, clock=FixedClock(), people=PEOPLE)
        module = build_module(app_settings().token_actors(), service)
        self.app: FastAPI = create_app(app_settings(), modules=(module,))

    def http(self, actor: Actor) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app),
            base_url=BASE,
            headers={"Authorization": f"Bearer {TOKEN[actor.id]}"},
            timeout=httpx2.Timeout(10),
        )

    def mcp(self, actor: Actor) -> Mcp:
        def factory(
            headers: dict[str, str] | None = None,
            timeout: httpx2.Timeout | None = None,
            auth: httpx2.Auth | None = None,
            *,
            follow_redirects: bool = True,
        ) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self.app),
                base_url=BASE,
                headers=headers,
                timeout=timeout,
                auth=auth,
                follow_redirects=follow_redirects,
            )

        headers = {"Authorization": f"Bearer {TOKEN[actor.id]}"}
        transport = StreamableHttpTransport(
            f"{BASE}/mcp", headers=headers, httpx_client_factory=factory
        )
        return Client(transport)


@asynccontextmanager
async def running(store: Repository) -> AsyncGenerator[Running]:
    served = Running(store)
    async with served.app.router.lifespan_context(served.app):
        yield served


def rest[M: BaseModel](model: type[M], reply: httpx2.Response) -> M:
    assert reply.status_code == 200, reply.text
    return model.model_validate_json(reply.content)


async def tool[M: BaseModel](
    model: type[M], client: Mcp, name: str, args: Mapping[str, object]
) -> M:
    result = await client.call_tool(name, dict(args))
    return model.model_validate(result.structured_content)


async def raw(client: Mcp, name: str, args: Mapping[str, object]) -> Data:
    result = await client.call_tool(name, dict(args))
    content = result.structured_content
    assert isinstance(content, dict)
    return content


def choices(view: SessionView) -> dict[str, str | None]:
    return {i.item_id: i.choice for i in view.feedback.impacts}


type Key = Callable[[], str]


@pytest.fixture
def key() -> Key:
    count = iter(range(1, 1000))
    return lambda: f"journey-{next(count)}"


def write(version: int, key: Key, **fields: object) -> Data:
    body: Data = {"version": version, "retry_key": key()}
    for name, value in fields.items():
        assert isinstance(value, (str, int, bool, dict))
        body[name] = value
    return body


async def round_one(store: Repository, key: Key) -> tuple[str, int]:
    """The drafting agent opens the session over MCP and brings the humans in; Cleo answers.

    An agent owner may grant roles only to configured humans, so it makes Ada a co-owner and
    Cleo the reviewer; the humans decide and sign. Cleo answers both cards over MCP, retrying one.
    """
    async with (
        running(store) as service,
        service.mcp(AGENT) as agent,
        service.mcp(REVIEWER) as cleo,
    ):
        made = await tool(
            SessionView, agent, "sessions_create_session", {"content": museum(), "retry_key": "c"}
        )
        sid, version = made.id, made.version
        assert made.members == {AGENT.id: "owner"}
        for actor, role in ((OWNER, "owner"), (REVIEWER, "reviewer"), (READER, "reader")):
            command = {"action": "member", "data": {"id": actor.id, "role": role}}
            granted = {"sid": sid, **write(version, key, command=command)}
            version = (await tool(SessionView, agent, "sessions_change_session", granted)).version
        # It can never widen access for an agent, itself included.
        widen = {"action": "member", "data": {"id": AGENT.id, "role": "editor"}}
        with pytest.raises(ToolError, match=r"^Cannot change own membership Next: "):
            await raw(
                agent, "sessions_change_session", {"sid": sid, **write(version, key, command=widen)}
            )
        publish = {"sid": sid, "action": "publish", **write(version, key)}
        version = (await tool(SessionView, agent, "sessions_apply_action", publish)).version

        route_answer = write(
            version,
            key,
            item_id="Q1",
            revision=1,
            choice="change",
            comment="Give directions visitors can follow without stairs.",
            anchor={"field": "body", "start": 0, "end": 15, "quote": "Take the stairs"},
        )
        answer = {"sid": sid, "feedback": route_answer}
        first = await tool(SessionView, cleo, "sessions_record_feedback", answer)
        # A retry with the same key has one effect.
        retried = await tool(SessionView, cleo, "sessions_record_feedback", answer)
        assert retried.version == first.version
        hours = write(first.version, key, item_id="Q2", revision=1, choice="accept")
        answered = await tool(
            SessionView, cleo, "sessions_record_feedback", {"sid": sid, "feedback": hours}
        )
        note = write(
            answered.version,
            key,
            item_id="Q2",
            revision=1,
            comment="Check the board myself.",
            private=True,
        )
        await tool(SessionView, cleo, "sessions_record_feedback", {"sid": sid, "feedback": note})
    return sid, version


@pytest.mark.anyio
async def test_two_rounds_across_rest_and_mcp_with_a_restart(key: Key) -> None:
    store = MemorySessions()
    await two_rounds(store, store, key)


@pytest.mark.anyio
@pytest.mark.integration
async def test_two_rounds_survive_a_restart_over_postgres(
    key: Key, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    # Two repositories over one database: the second service starts from what the first stored.
    await two_rounds(SqlSessions(db_sessions), SqlSessions(db_sessions), key)


async def two_rounds(before: Repository, after: Repository, key: Key) -> None:
    """Round 1 on one service; then a restart over the same data, round 2 and the handover."""
    sid, stale_version = await round_one(before, key)
    # The service restarts over the same data.
    async with (
        running(after) as service,
        service.http(OWNER) as ada,
        service.mcp(AGENT) as agent,
        service.mcp(REVIEWER) as cleo,
        service.http(REVIEWER) as cleo_rest,
    ):
        view = rest(SessionView, await ada.get(f"{API}/{sid}"))
        assert choices(view) == {"Q1": "change", "Q2": "accept"}
        # A stale write is refused with the next step, and changes nothing but a kept copy.
        stale = write(stale_version, key, item_id="Q2", revision=1, choice="accept")
        refused = await cleo_rest.post(f"{API}/{sid}/feedback", json=stale)
        assert refused.status_code == 409
        assert set(refused.json()) == {"detail", "recovery"}
        kept = await cleo_rest.get(f"{API}/{sid}/recoveries")
        assert len(kept.json()["recoveries"]) == 1
        # Its recovery: the same change at the version just read, under the same key.
        reapplied = await cleo_rest.post(
            f"{API}/{sid}/feedback", json=stale | {"version": view.version}
        )
        view = rest(SessionView, reapplied)
        assert choices(view) == {"Q1": "change", "Q2": "accept"}
        settled = await cleo_rest.get(f"{API}/{sid}/recoveries")
        assert settled.json()["recoveries"] == []

        # Round 2 · the drafting agent revises over MCP: only the route changes.
        revise = {"sid": sid, "action": "revise", **write(view.version, key)}
        version = (await tool(SessionView, agent, "sessions_apply_action", revise)).version
        replace = {"action": "replace", "data": museum(ROUTE_R2)}
        changed = {"sid": sid, **write(version, key, command=replace)}
        version = (await tool(SessionView, agent, "sessions_change_session", changed)).version
        late = {"sid": sid, "action": "publish", **write(version - 1, key)}
        with pytest.raises(
            ToolError, match=r"^Version conflict: your change was kept for recovery"
        ):
            await raw(agent, "sessions_apply_action", late)
        published = await ada.post(f"{API}/{sid}/publish", json=write(version, key))
        version = rest(SessionView, published).version

        impacts = await tool(Impacts, cleo, "sessions_read_impacts", {"sid": sid, "revision": 2})
        assert {i.item_id: i.status for i in impacts.items} == {
            "Q1": "needs_review",
            "Q2": "current",
        }
        [q1] = [i for i in impacts.items if i.item_id == "Q1"]
        body_changes = [(c.before, c.after) for c in q1.changes if c.field == "body"]
        assert body_changes == [(ROUTE_R1, ROUTE_R2)]

        await round_two_handover(service, sid, version, key)


async def round_two_handover(service: Running, sid: str, version: int, key: Key) -> None:
    """Cleo re-answers the changed card, signs revision 2; the handover exports and packages."""
    async with (
        service.http(OWNER) as ada,
        service.mcp(REVIEWER) as cleo,
        service.http(REVIEWER) as cleo_rest,
    ):
        # Cleo re-answers only the changed card, over REST, and signs revision 2 over MCP.
        reanswer = write(version, key, item_id="Q1", revision=2, choice="accept")
        answered = await cleo_rest.post(f"{API}/{sid}/feedback", json=reanswer)
        version = rest(SessionView, answered).version
        ready = await tool(Readiness, cleo, "sessions_read_readiness", {"sid": sid, "revision": 2})
        assert ready.ready
        signoff = {"sid": sid, "signoff": write(version, key, revision=2)}
        signed = await tool(SessionView, cleo, "sessions_sign_revision", signoff)
        [signature] = signed.feedback.signatures
        assert signature.revision == 2
        assert choices(signed) == {"Q1": "accept", "Q2": "accept"}

        # Export: the HTML and JSON handover of revision 2, by their actual MIME types.
        html = await cleo_rest.get(f"{API}/{sid}/export", params={"format": "html", "revision": 2})
        assert html.headers["content-type"].startswith("text/html")
        assert signature.digest in html.text
        export = {"sid": sid, "format": "json", "revision": 2}
        snapshot = await raw(cleo, "sessions_export_handover", export)
        assert "Check the board myself." not in str(snapshot)

        # Package: exported by the owner over MCP, imported into a clean session over REST.
        async with service.mcp(OWNER) as ada_mcp:
            package = await raw(ada_mcp, "sessions_export_package", {"sid": sid})
        assert package["schema_version"] == 3
        assert "Check the board myself." not in str(package)
        # An import is a new session: it takes a fresh ID (the same one is a collision).
        copy = package | {"id": "visitor-guide-copy"}
        body = {"package": copy, "retry_key": key()}
        imported = rest(SessionView, await ada.post(f"{API}/import", json=body))
        assert imported.id == "visitor-guide-copy"
        assert imported.content.model_dump(mode="json") == package["content"]
        assert imported.members == {OWNER.id: "owner"}
        assert all(e.imported for e in imported.feedback.events)

        # The private note is Cleo's alone.
        private = {"scope": "private"}
        theirs = rest(FeedbackPage, await ada.get(f"{API}/{sid}/feedback", params=private))
        assert theirs.events == []
        mine = rest(FeedbackPage, await cleo_rest.get(f"{API}/{sid}/feedback", params=private))
        assert [e.comment for e in mine.events] == ["Check the board myself."]


# The backlog journey (issue 11 AC4, issue 12 AC1 and AC4): steps J1 to J11, shared with the web
# run in web/src/modules/sessions/ui/backlogJourney.test.tsx, over the museum package fixture
# (the GUIDE epic, GUIDE-1, and GUIDE-2 blocked by GUIDE-1).
GOLDEN = Path(__file__).parent / "modules" / "sessions" / "fixtures" / "museum_package.json"
SIGNS = "task-signs"
SIGNS_BODY = "- [ ] Draft the sign text\n- [ ] Print the signs\n"
NOTE = "Private: ask the studio about Sundays."


def package() -> Data:
    loaded = json.loads(GOLDEN.read_text())
    assert isinstance(loaded, dict)
    return loaded


def command(version: int, key: Key, action: str, data: Mapping[str, object]) -> Data:
    # Through JSON, so the literal test data types as the JSON a client sends.
    sent = json.loads(json.dumps({"action": action, "data": dict(data)}))
    assert isinstance(sent, dict)
    return {"version": version, "retry_key": key(), "command": sent}


def item(view: SessionView, item_id: str) -> Item:
    [found] = [i for i in view.content.items if i.id == item_id]
    return found


def as_imported(content: Content) -> Content:
    """What an import changes in content: each discussion entry is marked as imported."""
    copy = content.model_copy(deep=True)
    for record in copy.items:
        record.discussion = [e.model_copy(update={"imported": True}) for e in record.discussion]
    return copy


def dumps(content: Content) -> object:
    """Every field of every card, reference and item, as the JSON a client reads."""
    return content.model_dump(mode="json")


def shape(view: SessionView) -> object:
    """What a package round-trip keeps: items in order, their edges, scores and discussion."""
    report = view.report.get("items")
    assert isinstance(report, dict)
    return (
        [
            (i.id, i.children, i.blockers, [d.text for d in i.discussion])
            for i in view.content.items
        ],
        sorted(report),
        [score.get("score") if isinstance(score, dict) else None for score in report.values()],
    )


async def backlog_edits(store: Repository, key: Key) -> SessionView:
    """J1 to J5: import, then edit over REST and MCP, reparent and toggle a task."""
    async with running(store) as service, service.http(OWNER) as ada, service.mcp(AGENT) as agent:
        # J1 · Ada imports the published package, brings the team in, and opens a draft.
        imported = await ada.post(f"{API}/import", json={"package": package(), "retry_key": key()})
        view = rest(SessionView, imported)
        sid = view.id
        assert view.state == "published"
        assert [i.id for i in view.content.items] == ["epic-guide", "task-record", "task-kiosk"]
        golden = Content.model_validate(package()["content"])
        assert dumps(view.content) == dumps(as_imported(golden))  # every field, but provenance
        for actor, role in ((REVIEWER, "reviewer"), (AGENT, "editor"), (READER, "reader")):
            member = command(view.version, key, "member", {"id": actor.id, "role": role})
            view = rest(SessionView, await ada.post(f"{API}/{sid}/change", json=member))
        view = rest(
            SessionView, await ada.post(f"{API}/{sid}/revise", json=write(view.version, key))
        )
        assert view.state == "draft"

        # J2 · Ada adds GUIDE-3 under the epic over REST.
        added = {
            "id": SIGNS,
            "key": "GUIDE-3",
            "kind": "task",
            "title": "Signs for the east wing",
            "body": SIGNS_BODY,
            "labels": ["signage, print", "east wing"],
            "scope": "Entrance and room 3\nnot the shop",
            "acceptance": ["Signs match the audio guide"],
        }
        view = rest(
            SessionView,
            await ada.post(
                f"{API}/{sid}/change", json=command(view.version, key, "add_item", added)
            ),
        )
        under = {"id": "epic-guide", "relation": "children", "target": SIGNS}
        view = rest(
            SessionView,
            await ada.post(f"{API}/{sid}/change", json=command(view.version, key, "link", under)),
        )
        before = item(view, SIGNS).model_dump(mode="json")

        # J3 · The agent edits only the title and owner over MCP; every other field survives.
        patch = {"id": SIGNS, "title": "Signs for the east wing (draft)", "owner": "ada.owner"}
        changed = {"sid": sid, **command(view.version, key, "patch_item", patch)}
        view = await tool(SessionView, agent, "sessions_change_session", changed)
        after = item(view, SIGNS).model_dump(mode="json")
        kept = {k for k in before if k not in {"title", "owner", "updated_at", "provided"}}
        assert {k: after[k] for k in kept} == {k: before[k] for k in kept}
        assert after["labels"] == ["signage, print", "east wing"]

        # J4 · The agent reparents GUIDE-3 under GUIDE-1: one parent, both sides updated.
        move = {"id": "task-record", "relation": "children", "target": SIGNS}
        moved = {"sid": sid, **command(view.version, key, "link", move)}
        view = await tool(SessionView, agent, "sessions_change_session", moved)
        assert SIGNS in item(view, "task-record").children
        assert SIGNS not in item(view, "epic-guide").children

        # J5 · Ada ticks task 1 by index and line; a line that no longer matches is refused.
        stale = {"id": SIGNS, "index": 1, "line": "- [ ] Draft the sign text"}
        refused = await ada.post(
            f"{API}/{sid}/change", json=command(view.version, key, "toggle_task", stale)
        )
        assert refused.status_code == 422
        assert "Task line does not match" in refused.text
        tick = {"id": SIGNS, "index": 1, "line": "- [ ] Print the signs"}
        view = rest(
            SessionView,
            await ada.post(
                f"{API}/{sid}/change", json=command(view.version, key, "toggle_task", tick)
            ),
        )
        assert item(view, SIGNS).body == SIGNS_BODY.replace("[ ] Print", "[x] Print")
    return view


async def backlog_review(store: Repository, key: Key, view: SessionView) -> SessionView:
    """J6 to J8: publish, a private note and an answer, sign-off, then a revision that is not."""
    sid = view.id
    async with (
        running(store) as service,
        service.http(OWNER) as ada,
        service.mcp(AGENT) as agent,
        service.http(REVIEWER) as cleo,
        service.http(READER) as dev,
    ):
        # J6 · Publish; Cleo keeps a private note and accepts GUIDE-3.
        view = rest(
            SessionView, await ada.post(f"{API}/{sid}/publish", json=write(view.version, key))
        )
        number = view.revision
        note = write(
            view.version, key, item_id="task-record", revision=number, comment=NOTE, private=True
        )
        view = rest(SessionView, await cleo.post(f"{API}/{sid}/feedback", json=note))
        accept = write(view.version, key, item_id=SIGNS, revision=number, choice="accept")
        view = rest(SessionView, await cleo.post(f"{API}/{sid}/feedback", json=accept))

        # J7 · Cleo signs, owning an exception for each blocker the readiness lists.
        ready = rest(
            Readiness, await cleo.get(f"{API}/{sid}/readiness", params={"revision": number})
        )
        # One exception per blocked item, however many blockers it has.
        blocked = dict.fromkeys(b.item_id for b in ready.blockers)
        exceptions = [
            {
                "item_id": item_id,
                "owner": REVIEWER.id,
                "reason": "Tracked for the spring opening.",
                "date": "2026-03-01",
                "scope": item_id,
            }
            for item_id in blocked
        ]
        sign = {
            "version": view.version,
            "retry_key": key(),
            "revision": number,
            "exceptions": exceptions,
        }
        view = rest(SessionView, await cleo.post(f"{API}/{sid}/sign", json=sign))
        assert [s.revision for s in view.feedback.signatures] == [number]

        # J7b · Ada makes dev (a reader until now) a second reviewer. Dev sees the revision as
        # ready: readiness applies Cleo's exceptions. Dev's own signature still covers only what
        # dev approves, so signing with none is refused, and approving each one signs.
        grant = command(view.version, key, "member", {"id": READER.id, "role": "reviewer"})
        view = rest(SessionView, await ada.post(f"{API}/{sid}/change", json=grant))
        again = rest(
            Readiness, await dev.get(f"{API}/{sid}/readiness", params={"revision": number})
        )
        assert again.ready
        bare = {"version": view.version, "retry_key": key(), "revision": number, "exceptions": []}
        refused = await dev.post(f"{API}/{sid}/sign", json=bare)
        assert refused.status_code == 422, refused.text
        own = [
            e | {"owner": REVIEWER.id, "reason": "Agreed: after the opening."} for e in exceptions
        ]
        mine = {"version": view.version, "retry_key": key(), "revision": number, "exceptions": own}
        view = rest(SessionView, await dev.post(f"{API}/{sid}/sign", json=mine))
        assert [s.actor.id for s in view.feedback.signatures] == [REVIEWER.id, READER.id]

        # J8 · Ada revises; the agent discusses GUIDE-3 and edits its scope. The next revision is
        # unsigned, and Cleo's answer on GUIDE-3 is stale against the revision she answered.
        view = rest(
            SessionView, await ada.post(f"{API}/{sid}/revise", json=write(view.version, key))
        )
        talk = {
            "sid": sid,
            **command(
                view.version, key, "discuss", {"id": SIGNS, "text": "Print on recycled card."}
            ),
        }
        view = await tool(SessionView, agent, "sessions_change_session", talk)
        assert [d.text for d in item(view, SIGNS).discussion] == ["Print on recycled card."]
        scope = {
            "sid": sid,
            **command(view.version, key, "patch_item", {"id": SIGNS, "scope": "Entrance only"}),
        }
        view = await tool(SessionView, agent, "sessions_change_session", scope)
        view = rest(
            SessionView, await ada.post(f"{API}/{sid}/publish", json=write(view.version, key))
        )
        assert view.revision == number + 1
        assert all(s.revision == number for s in view.feedback.signatures)
        impacts = rest(
            Impacts, await cleo.get(f"{API}/{sid}/impacts", params={"revision": view.revision})
        )
        [signs] = [i for i in impacts.items if i.item_id == SIGNS]
        assert (signs.status, signs.baseline) == ("needs_review", number)
        assert ("Entrance and room 3\nnot the shop", "Entrance only") in [
            (c.before, c.after) for c in signs.changes if c.field == "scope"
        ]
        return rest(SessionView, await ada.get(f"{API}/{sid}"))


async def backlog_handover(store: Repository, left: SessionView) -> None:
    """J9 to J11: a restart reads back the same session; a package round-trip; private notes."""
    async with running(store) as service, service.http(OWNER) as ada, service.http(READER) as dev:
        # J9 · After the restart the session reads back as it was left.
        sid = left.id
        view = rest(SessionView, await ada.get(f"{API}/{sid}"))
        assert item(view, SIGNS).scope == "Entrance only"
        assert view.model_dump(mode="json") == left.model_dump(mode="json")  # as it was left

        # J10 · The owner's package imports into a fresh store with the same backlog; the same ID
        # in the same store is a collision; the private note travels nowhere.
        packed = await ada.get(f"{API}/{sid}/package")
        assert packed.status_code == 200, packed.text
        pack = packed.json()
        assert pack["schema_version"] == 3
        assert NOTE not in packed.text
        again = await ada.post(f"{API}/import", json={"package": pack, "retry_key": "again"})
        assert again.status_code == 409
    async with running(MemorySessions()) as fresh, fresh.http(OWNER) as ada2:
        copy = rest(
            SessionView,
            await ada2.post(f"{API}/import", json={"package": pack, "retry_key": "copy"}),
        )
        assert shape(copy) == shape(view)
        assert dumps(copy.content) == dumps(
            as_imported(view.content)
        )  # every field, but provenance

    # J11 · No one else reads Cleo's note: not the reader's view, history or private scope.
    async with (
        running(store) as service,
        service.http(READER) as dev,
        service.http(REVIEWER) as cleo,
    ):
        seen = [
            (await dev.get(f"{API}/{sid}")).text,
            (await dev.get(f"{API}/{sid}/history")).text,
            (await dev.get(f"{API}/{sid}/feedback", params={"scope": "private"})).text,
        ]
        assert all(NOTE not in text for text in seen)
        mine = rest(
            FeedbackPage, await cleo.get(f"{API}/{sid}/feedback", params={"scope": "private"})
        )
        assert [e.comment for e in mine.events] == [NOTE]


@pytest.mark.anyio
async def test_the_backlog_journey_across_rest_and_mcp_with_a_restart(key: Key) -> None:
    store = MemorySessions()
    view = await backlog_edits(store, key)
    left = await backlog_review(store, key, view)
    await backlog_handover(store, left)


@pytest.mark.anyio
@pytest.mark.integration
async def test_the_backlog_journey_survives_a_restart_over_postgres(
    key: Key, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    view = await backlog_edits(SqlSessions(db_sessions), key)
    left = await backlog_review(SqlSessions(db_sessions), key, view)
    # A new repository over the same database: nothing is carried in memory.
    await backlog_handover(SqlSessions(db_sessions), left)
