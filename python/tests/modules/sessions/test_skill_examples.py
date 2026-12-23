"""The skill packs' examples are true: their tool calls fit the real tools, and the fictional
backlog fixtures replay through the service with the impacts and blockers they claim.
"""

import json
import re
from pathlib import Path

import pytest
from fastmcp import Client

from review_sessions.main import build_mcp_server, create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT
from review_sessions.modules.review.module import build_module as build_review
from review_sessions.modules.sessions.application.decisions import (
    handover,
    impacts,
    readiness,
)
from review_sessions.modules.sessions.application.reviews import ReviewService
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.backlog import PROTECTED
from review_sessions.modules.sessions.domain.feedback import (
    FeedbackInput,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Command,
    Content,
    Data,
    Item,
    Session,
)
from review_sessions.modules.sessions.ports.inbound import Target
from tests.conftest import app_settings
from tests.modules.sessions.conftest import AGENT, OWNER, REVIEWER
from tests.modules.sessions.mcp_client import mcp_client

ACTORS = {actor.id: actor for actor in (OWNER, REVIEWER, AGENT)}
CALL = re.compile(r"```json\n(\{\"tool\".*?\})\n```", re.DOTALL)
ARGUMENT_MODELS = {
    ("sessions_create_session", "content"): Content,
    ("sessions_record_feedback", "feedback"): FeedbackInput,
    ("sessions_sign_revision", "signoff"): SignInput,
    ("sessions_change_session", "command"): Command,
}


def example(path: str) -> Data:
    loaded = json.loads((SKILLS_ROOT / path).read_text())
    assert isinstance(loaded, dict)
    return loaded


def tool_calls() -> list[tuple[Path, Data]]:
    found = [
        (path, json.loads(block))
        for path in sorted(SKILLS_ROOT.glob("*/references/tools.md"))
        for block in CALL.findall(path.read_text())
    ]
    assert len(found) > 15
    return found


@pytest.mark.anyio
async def test_every_example_tool_call_fits_a_real_tool(module: Module) -> None:
    async with Client(build_mcp_server((module, build_review()))) as client:
        schemas = {tool.name: tool.input_schema for tool in await client.list_tools()}
    for path, call in tool_calls():
        name, arguments = call["tool"], call["arguments"]
        assert isinstance(name, str)
        assert isinstance(arguments, dict)
        where = f"{path.parent.parent.name}: {name}"
        assert name in schemas, where
        assert set(arguments) <= set(schemas[name]["properties"]), where
        assert set(schemas[name].get("required", [])) <= set(arguments), where
        for (tool, argument), model in ARGUMENT_MODELS.items():
            if tool == name:
                model.model_validate(arguments[argument])


def test_the_template_and_round_one_are_valid_drafts() -> None:
    Content.model_validate(example("review-start/templates/session.json"))
    Content.model_validate(example("review-start/examples/backlog-round-1.json")["content"])
    items = example("review-start/templates/items.json")["items"]
    assert isinstance(items, list)
    for item in items:
        Item.model_validate(item)


class Replay:
    def __init__(self, service: Service) -> None:
        self.service = service
        self.opener = AGENT
        self.session: Session
        self.keys = 0

    def key(self) -> str:
        self.keys += 1
        return f"replay-{self.keys}"

    def target(self) -> Target:
        return Target(sid=self.session.id, version=self.session.version, retry_key=self.key())

    async def command(self, action: str, data: Data) -> None:
        command = Command(action=action, data=data)
        self.session = await self.service.mutate(self.opener, self.target(), command)

    async def answer(self, entry: object) -> None:
        assert isinstance(entry, dict)
        actor = ACTORS[str(entry["actor"])]
        body = entry["feedback"]
        assert isinstance(body, dict)
        target = self.target()
        request = FeedbackInput.model_validate(
            body | {"version": target.version, "retry_key": target.retry_key}
        )
        self.session = await ReviewService(self.service).record_feedback(actor, target, request)


def shown(example: object, real: object, where: str) -> None:
    """An example block that shows tool output holds only what that output really has.

    Every key it shows exists in the real output with the same value (the real output may have
    more keys); a list shows every element, in order.
    """
    if isinstance(example, dict):
        assert isinstance(real, dict), where
        for key, value in example.items():
            assert key in real, f"{where}: the real output has no {key!r}"
            shown(value, real[key], f"{where}.{key}")
    elif isinstance(example, list):
        assert isinstance(real, list), where
        assert len(example) == len(real), f"{where}: {len(example)} shown, {len(real)} real"
        for index, (value, actual) in enumerate(zip(example, real, strict=True)):
            shown(value, actual, f"{where}[{index}]")
    else:
        assert example == real, (
            f"{where}: shows {example!r}, the real output has {actual_repr(real)}"
        )


def actual_repr(value: object) -> str:
    return repr(value)


async def fill_the_gap_and_sign(replay: Replay, close: Data, signer: Actor) -> None:
    """The score gap is filled, the quality blocker clears and revision 4 is signed."""
    fixed = close["fixed"]
    assert isinstance(fixed, dict)
    for change in fixed["changes"]:  # pyrefly: ignore[not-iterable] fixture JSON
        assert isinstance(change, dict)
        await replay.command(str(change["action"]), change["data"])  # pyrefly: ignore[bad-argument-type] fixture JSON
    gaps = [b.item_id for b in readiness(replay.session, 4).blockers if b.kind == "quality"]
    assert gaps == fixed["quality_blockers_on_revision_4"]
    for entry in fixed["answers_on_revision_4"]:  # pyrefly: ignore[not-iterable] fixture JSON
        await replay.answer(entry)
    final = readiness(replay.session, 4)
    shown(fixed["readiness_on_revision_4"], final.model_dump(mode="json"), "readiness r4")
    signoff = fixed["signoff"]
    assert isinstance(signoff, dict)
    target = replay.target()
    body = SignInput.model_validate(
        signoff | {"version": target.version, "retry_key": target.retry_key}
    )
    replay.session = await ReviewService(replay.service).sign(signer, target, body)
    assert readiness(replay.session, 4).signed


@pytest.mark.anyio
async def test_the_backlog_fixtures_replay_as_claimed(service: Service) -> None:
    one = example("review-start/examples/backlog-round-1.json")
    two = example("review-iterate/examples/backlog-round-2.json")
    close = example("review-close/examples/backlog-signoff.json")
    replay = Replay(service)
    content = Content.model_validate(one["content"])
    replay.opener = ACTORS[str(one["opened_by"])]
    replay.session = await service.create(replay.opener, content, "replay-create")
    grants = one["grants"]
    assert isinstance(grants, dict)
    for member, role in grants.items():
        await replay.command("member", {"id": member, "role": role})
    for item in one["add_items"]:  # pyrefly: ignore[not-iterable] fixture JSON
        assert isinstance(item, dict)
        await replay.command("add_item", item)
    await replay.command("publish", {})
    for entry in two["answers_on_revision_1"]:  # pyrefly: ignore[not-iterable] fixture JSON
        await replay.answer(entry)
    change = two["change_for_revision_2"]
    assert isinstance(change, dict)
    await replay.command(str(change["action"]), change["data"])  # pyrefly: ignore[bad-argument-type] fixture JSON
    await replay.command("publish", {})

    shown(two["impacts_on_revision_2"], impacts(replay.session, 2).model_dump(mode="json"), "r2")
    for entry in two["answers_on_revision_2"]:  # pyrefly: ignore[not-iterable] fixture JSON
        await replay.answer(entry)

    ready = readiness(replay.session, 2).model_dump(mode="json")
    shown(two["still_blocking"], ready["blockers"], "still_blocking")
    shown(close["readiness_before"], ready, "readiness_before")

    signoff = close["signoff"]
    assert isinstance(signoff, dict)
    signer = ACTORS[str(close["signer"])]
    target = replay.target()
    body = SignInput.model_validate(
        signoff | {"version": target.version, "retry_key": target.retry_key}
    )
    replay.session = await ReviewService(service).sign(signer, target, body)
    snapshot = handover(replay.session, close["revision"])  # pyrefly: ignore[bad-argument-type] fixture JSON
    shown(close["handover"], json.loads(json.dumps(snapshot)), "handover")

    # A changed dependency and a score gap, replayed as the fixture claims.
    reopened = close["reopened"]
    assert isinstance(reopened, dict)
    for change in reopened["changes"]:  # pyrefly: ignore[not-iterable] fixture JSON
        assert isinstance(change, dict)
        await replay.command(str(change["action"]), change["data"])  # pyrefly: ignore[bad-argument-type] fixture JSON
    found = impacts(replay.session, 3).model_dump(mode="json")
    shown(reopened["impacts_on_revision_3"], found, "impacts r3")
    later = readiness(replay.session, 3).model_dump(mode="json")
    shown(reopened["blocking_on_revision_3"], later["blockers"], "blocking r3")

    await fill_the_gap_and_sign(replay, close, signer)


def test_examples_name_only_fictional_members() -> None:
    for path in SKILLS_ROOT.glob("*/examples/backlog-*.json"):
        text = path.read_text()
        for name in re.findall(r'"(?:actor|signer|owner)": "([^"]+)"', text):
            assert name in ACTORS, (path.name, name)


STORY = ("review-start", "review-iterate", "review-close")
VERSIONED = {"sessions_record_feedback": "feedback", "sessions_sign_revision": "signoff"}


def acting(call: Data) -> Actor:
    """Who makes an example call: Cleo for her own keys, else the agent that opened it."""
    arguments = call["arguments"]
    assert isinstance(arguments, dict)
    body = arguments.get(VERSIONED.get(str(call["tool"]), ""), arguments)
    key = body.get("retry_key", "") if isinstance(body, dict) else ""
    return REVIEWER if str(key).startswith("cleo-") else AGENT


@pytest.mark.anyio
async def test_the_example_calls_run_in_order_as_one_story(module: Module) -> None:
    """Every example call, in its documented order across the
    three packs, runs on a real server, and each example's version is the server's version."""
    app = create_app(app_settings(), modules=(module, build_review()))
    sid, version = "", 0
    stale: list[str] = []
    failed: list[str] = []
    async with app.router.lifespan_context(app):
        for skill in STORY:
            path = SKILLS_ROOT / skill / "references" / "tools.md"
            for block in CALL.findall(path.read_text()):
                call = json.loads(block)
                name, arguments = str(call["tool"]), call["arguments"]
                where = f"{skill}: {name} {json.dumps(arguments)[:80]}"
                body = arguments.get(VERSIONED.get(name, ""), arguments)
                if "version" in body and body["version"] != version:
                    stale.append(f"{where}: says version {body['version']}, server has {version}")
                    body["version"] = version
                if "sid" in arguments:
                    arguments["sid"] = sid
                async with mcp_client(app, acting(call)) as client:
                    result = await client.call_tool(name, arguments, raise_on_error=False)
                if result.is_error:
                    failed.append(f"{where}: {result.content}")
                    continue
                found = result.structured_content
                if isinstance(found, dict) and "version" in found and "id" in found:
                    sid, version = str(found["id"]), int(found["version"])
    assert not failed, "\n".join(failed)
    assert not stale, "\n".join(stale)
    assert version > 0


# An action outside the review session: sign-off never authorises one (review-close tools L1).
EXTERNAL = re.compile(
    r"\b(open|create|file|push|post|send|publish|deploy|email|message|notify|merge|upload)\w*\b",
    re.IGNORECASE,
)


def next_steps(node: object, path: str) -> list[tuple[str, dict[str, object]]]:
    """Every next-step block (a key ending in "next") in an example, with where it is."""
    found: list[tuple[str, dict[str, object]]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            where = f"{path}.{key}"
            if str(key).endswith("next") and isinstance(value, dict):
                found.append((where, value))
            found += next_steps(value, where)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += next_steps(value, f"{path}[{index}]")
    return found


def test_no_example_next_step_acts_outside_the_session() -> None:
    """A next step prepares locally and names its stop; any outside action waits for approval."""
    steps = [
        step
        for path in sorted(SKILLS_ROOT.glob("*/examples/*.json"))
        for step in next_steps(json.loads(path.read_text()), path.name)
    ]
    assert len(steps) >= 2  # backlog-signoff and handoff both carry one
    for where, step in steps:
        assert not EXTERNAL.search(str(step["action"])), where
        assert step.get("stop"), where


def test_the_item_field_table_lists_every_field_a_caller_sets() -> None:
    """fields.md's Item table names each Item field except those the server alone keeps."""
    text = (SKILLS_ROOT / "review-start" / "references" / "fields.md").read_text()
    table = text.split("## Item", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("| I")]
    named = {name for row in rows for name in re.findall(r"`([a-z_]+)`", row.split("|")[2])}
    settable = set(Item.model_fields) - (PROTECTED - {"id"})
    assert named >= settable, sorted(settable - named)
    assert named <= set(Item.model_fields), sorted(named - set(Item.model_fields))
