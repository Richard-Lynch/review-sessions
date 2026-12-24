"""REST, HTTP only: the two-round worked example, denials, pagination, exports and the contract."""

import json
import re
from typing import NoReturn
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from sqlalchemy.exc import ProgrammingError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from structlog.testing import capture_logs

from review_sessions import observability
from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT
from review_sessions.modules.sessions.adapters import rest as rest_module
from review_sessions.modules.sessions.adapters.commands import (
    Alternative,
    ChangeCommand,
    to_command,
)
from review_sessions.modules.sessions.adapters.gateway import (
    ActionInput,
    ChangeInput,
    CreateInput,
    ImportInput,
)
from review_sessions.modules.sessions.application.decisions import SessionView
from review_sessions.modules.sessions.application.service import MAX_CURSOR, Service
from review_sessions.modules.sessions.domain.feedback import (
    ExceptionRecord,
    FeedbackInput,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import Actor, Session
from review_sessions.problem import RECOVERY, UNLISTED_RECOVERY, ProblemBody, http_problem_response
from tests.conftest import USER_CONTENT, app_settings, authorization, generic_failure
from tests.modules.sessions.conftest import (
    AGENT,
    EDITOR,
    OUTSIDER,
    OWNER,
    READER,
    REVIEWER,
    TOKEN,
    bearer,
    guide,
)
from tests.modules.sessions.round_trip import Body, round_trip

API = "/api/sessions/v1"
ADA, CLEO = bearer(OWNER), bearer(REVIEWER)


def ok(reply: Response) -> Response:
    assert reply.status_code == 200, reply.text
    return reply


class Http:
    """A plain HTTP client of the contract, tracking the session version."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.sid = ""
        self.version = 0
        self.keys = 0

    def key(self) -> str:
        self.keys += 1
        return f"http-{self.keys}"

    def track(self, reply: Response) -> Response:
        body = ok(reply).json()
        self.sid, self.version = body["id"], body["version"]
        return reply

    def create(self) -> Response:
        body = {"content": guide().model_dump(mode="json"), "retry_key": "create"}
        return self.track(self.client.post(API, json=body, headers=ADA))

    def action(self, action: str, data: dict[str, object] | None = None) -> Response:
        body = {"version": self.version, "retry_key": self.key(), "data": data or {}}
        return self.track(self.client.post(f"{API}/{self.sid}/{action}", json=body, headers=ADA))

    def change(self, action: str, data: dict[str, object]) -> Response:
        body = {
            "version": self.version,
            "retry_key": self.key(),
            "command": {"action": action, "data": data},
        }
        return self.track(self.client.post(f"{API}/{self.sid}/change", json=body, headers=ADA))

    def feedback(self, headers: dict[str, str], **fields: object) -> Response:
        body = {"version": self.version, "retry_key": self.key(), "revision": 1, **fields}
        return self.client.post(f"{API}/{self.sid}/feedback", json=body, headers=headers)


@pytest.fixture
def http(client: TestClient) -> Http:
    driver = Http(client)
    driver.create()
    driver.change("member", {"id": REVIEWER.id, "role": "reviewer"})
    driver.change("member", {"id": READER.id, "role": "reader"})
    driver.action("publish")
    return driver


def test_the_two_round_example_over_http_alone(http: Http, client: TestClient) -> None:
    http.track(http.feedback(CLEO, item_id="Q1", choice="accept"))
    http.track(http.feedback(CLEO, item_id="Q2", choice="change", comment="Add the lift."))
    data = guide().model_dump(mode="json")
    data["cards"][1]["body"] = "Take the lift to the first floor."
    http.action("revise")
    http.change("replace", data)
    http.action("publish")
    impacts = ok(client.get(f"{API}/{http.sid}/impacts", headers=CLEO)).json()
    by_id = {i["item_id"]: i["status"] for i in impacts["items"]}
    assert by_id == {"Q1": "current", "Q2": "needs_review"}
    for item_id in ("Q2",):
        body = {"version": http.version, "retry_key": http.key(), "revision": 2, "item_id": item_id}
        http.track(
            client.post(
                f"{API}/{http.sid}/feedback", json=body | {"choice": "accept"}, headers=CLEO
            )
        )
    sign = {"version": http.version, "retry_key": http.key(), "revision": 2}
    view = http.track(client.post(f"{API}/{http.sid}/sign", json=sign, headers=CLEO))
    assert view.json()["feedback"]["signatures"][0]["revision"] == 2
    as_html = client.get(f"{API}/{http.sid}/export", params={"format": "html"}, headers=CLEO)
    as_json = client.get(
        f"{API}/{http.sid}/export", params={"format": "json", "revision": 2}, headers=CLEO
    )
    assert as_html.headers["content-type"] == "text/html; charset=utf-8"
    assert as_json.headers["content-type"] == "application/json"
    assert "attachment" in as_json.headers["content-disposition"]
    snapshot = as_json.json()
    assert snapshot["read_only"] is True
    assert snapshot["signatures"][0]["digest"] in as_html.text


def test_no_token_or_an_unknown_one_is_401(client: TestClient) -> None:
    for headers in (
        {},
        {"Authorization": authorization("not-a-real-token-at-all")},
        {"Authorization": "Basic x"},
    ):
        reply = client.get(API, headers=headers)
        assert reply.status_code == 401
        assert set(reply.json()) == {"detail", "recovery"}
        assert reply.headers["www-authenticate"] == "Bearer"


def test_a_body_claiming_another_actor_is_rejected(http: Http) -> None:
    reply = http.feedback(CLEO, item_id="Q1", comment="hi", actor={"id": OWNER.id, "kind": "human"})
    assert reply.status_code == 422
    assert http.client.get(f"{API}/{http.sid}/feedback", headers=ADA).json()["events"] == []


def test_a_header_claiming_another_actor_is_ignored(http: Http) -> None:
    spoof = CLEO | {"X-Actor": OWNER.id, "X-Forwarded-User": OWNER.id}
    view = http.track(http.feedback(spoof, item_id="S1", comment="From Cleo."))
    assert view.json()["actor"] == REVIEWER.model_dump()
    events = http.client.get(f"{API}/{http.sid}/feedback", headers=ADA).json()["events"]
    assert [e["actor"]["id"] for e in events] == [REVIEWER.id]


@pytest.mark.parametrize(
    ("headers", "path", "status"),
    [
        (bearer(OUTSIDER), "", 403),
        (ADA, "/feedback", 403),
        (bearer(READER), "/package", 403),
    ],
)
def test_denied_access_writes_nothing(
    http: Http, headers: dict[str, str], path: str, status: int
) -> None:
    before = ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["version"]
    if path == "/feedback":
        headers = bearer(OUTSIDER)
        reply = http.feedback(headers, item_id="Q1", comment="Let me in.")
    else:
        reply = http.client.get(f"{API}/{http.sid}{path}", headers=headers)
    assert reply.status_code == status
    assert set(reply.json()) == {"detail", "recovery"}
    assert ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["version"] == before


def test_unknown_ids_are_404(http: Http) -> None:
    assert http.client.get(f"{API}/nope", headers=ADA).status_code == 404
    assert http.client.get(f"{API}/{http.sid}/revisions/9", headers=ADA).status_code == 404
    assert http.client.get(f"{API}/{http.sid}/records/nope", headers=ADA).status_code == 404
    assert http.feedback(CLEO, item_id="nope", comment="x").status_code == 404


def test_stale_writes_are_409_and_kept_for_recovery(http: Http) -> None:
    stale = http.version
    http.track(http.feedback(CLEO, item_id="S1", comment="first"))
    body = {
        "version": stale,
        "retry_key": "late",
        "revision": 1,
        "item_id": "S1",
        "comment": "late",
    }
    reply = http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO)
    assert reply.status_code == 409
    assert "Refresh" in reply.json()["detail"] or "refresh" in reply.json()["recovery"].lower()
    kept = ok(http.client.get(f"{API}/{http.sid}/recoveries", headers=CLEO)).json()["recoveries"]
    assert len(kept) == 1
    assert (
        ok(http.client.get(f"{API}/{http.sid}/recoveries", headers=ADA)).json()["recoveries"] == []
    )


def test_duplicate_retries_have_one_effect(http: Http) -> None:
    body = {
        "version": http.version,
        "retry_key": "once",
        "revision": 1,
        "item_id": "Q1",
        "choice": "accept",
    }
    first = ok(http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO)).json()
    again = ok(http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO)).json()
    assert first == again
    conflict = http.client.post(
        f"{API}/{http.sid}/feedback", json=body | {"choice": "defer"}, headers=CLEO
    )
    assert conflict.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"item_id": "Q1"},
        {"item_id": "Q1", "choice": "maybe"},
        {"item_id": "Q1", "comment": "x", "anchor": {"start": 3, "end": 1, "quote": "ab"}},
        {"item_id": "Q1", "comment": "x" * 50_001},
    ],
)
def test_invalid_payloads_are_422_without_writes(http: Http, body: dict[str, object]) -> None:
    before = http.version
    assert http.feedback(CLEO, **body).status_code == 422
    assert ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["version"] == before


def test_feedback_and_history_page_and_resume_after_restart(http: Http) -> None:
    for n in range(5):
        http.track(http.feedback(CLEO, item_id="S1", comment=f"note {n}"))
    first = ok(
        http.client.get(f"{API}/{http.sid}/feedback", params={"limit": 2}, headers=ADA)
    ).json()
    assert [e["seq"] for e in first["events"]] == [1, 2]
    resumed = TestClient(http.client.app)  # a new client: only the cursor carries over
    rest = ok(
        resumed.get(
            f"{API}/{http.sid}/feedback", params={"cursor": first["next_cursor"]}, headers=ADA
        )
    ).json()
    assert [e["seq"] for e in rest["events"]] == [3, 4, 5]
    assert rest["next_cursor"] is None
    history = ok(
        http.client.get(f"{API}/{http.sid}/history", params={"limit": 3}, headers=ADA)
    ).json()
    assert len(history["events"]) == 3
    assert history["next_cursor"] == 3
    assert (
        http.client.get(
            f"{API}/{http.sid}/feedback", params={"limit": 201}, headers=ADA
        ).status_code
        == 422
    )


def test_list_pages_through_sessions(client: TestClient) -> None:
    for n in range(3):
        body = {"content": guide().model_dump(mode="json"), "retry_key": f"s{n}"}
        ok(client.post(API, json=body, headers=ADA)).json()
    page = ok(client.get(API, params={"limit": 2}, headers=ADA)).json()
    assert len(page["sessions"]) == 2
    rest = ok(client.get(API, params={"cursor": page["next_cursor"]}, headers=ADA)).json()
    assert len(rest["sessions"]) == 1
    assert ok(client.get(API, headers=bearer(OUTSIDER))).json()["sessions"] == []


def test_private_notes_stay_out_of_other_readers_and_the_package(http: Http) -> None:
    http.track(http.feedback(CLEO, item_id="Q2", comment="Ask the curator.", private=True))
    for path in ("", "/feedback", "/history", "/package", "/export"):
        assert "curator" not in http.client.get(f"{API}/{http.sid}{path}", headers=ADA).text
    mine = ok(
        http.client.get(f"{API}/{http.sid}/feedback", params={"scope": "private"}, headers=CLEO)
    ).json()
    assert [e["comment"] for e in mine["events"]] == ["Ask the curator."]


def test_the_package_round_trips_into_a_clean_session(http: Http) -> None:
    http.track(http.feedback(CLEO, item_id="Q1", choice="accept", comment="Fine."))
    package = ok(http.client.get(f"{API}/{http.sid}/package", headers=ADA)).json()
    assert package["schema_version"] == 3
    copy = package | {"id": "museum-copy"}
    imported = ok(
        http.client.post(f"{API}/import", json={"package": copy, "retry_key": "imp"}, headers=ADA)
    ).json()
    assert imported["content"] == package["content"]
    assert imported["members"] == {OWNER.id: "owner"}
    assert all(e["imported"] for e in imported["feedback"]["events"])
    bad = http.client.post(
        f"{API}/import", json={"package": {"schema_version": 1}, "retry_key": "x"}, headers=ADA
    )
    assert bad.status_code == 422
    assert set(bad.json()) == {"detail", "recovery"}


def test_hostile_text_is_inert_in_the_html_export(http: Http) -> None:
    http.track(
        http.feedback(
            CLEO, item_id="Q1", comment='<script>alert(1)</script><a href="https://x.invalid">x</a>'
        )
    )
    page = http.client.get(f"{API}/{http.sid}/export", params={"format": "html"}, headers=ADA)
    assert "<script" not in page.text
    assert "<a " not in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"


def test_a_record_reads_alone(http: Http) -> None:
    record = ok(
        http.client.get(f"{API}/{http.sid}/records/R1", params={"revision": 1}, headers=ADA)
    ).json()
    assert record["record"]["locator"] == "maps/access.md"


CONTRACT = {
    API: {"get", "post"},
    f"{API}/import": {"post"},
    f"{API}/{{sid}}": {"get"},
    f"{API}/{{sid}}/feedback": {"get", "post"},
    f"{API}/{{sid}}/sign": {"post"},
    f"{API}/{{sid}}/change": {"post"},
    f"{API}/{{sid}}/export": {"get"},
    f"{API}/{{sid}}/package": {"get"},
    f"{API}/{{sid}}/items": {"get"},
    f"{API}/{{sid}}/history": {"get"},
    f"{API}/{{sid}}/revisions/{{number}}": {"get"},
    f"{API}/{{sid}}/records/{{record_id}}": {"get"},
    f"{API}/{{sid}}/impacts": {"get"},
    f"{API}/{{sid}}/readiness": {"get"},
    f"{API}/{{sid}}/recoveries": {"get"},
    f"{API}/{{sid}}/recoveries/{{recovery_id}}": {"delete"},
    f"{API}/{{sid}}/{{action}}": {"post"},
}


def test_openapi_reproduces_the_contract(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    paths = {p: set(ops) for p, ops in spec["paths"].items() if p.startswith(API)}
    assert paths == CONTRACT
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    for path, ops in spec["paths"].items():
        if path.startswith(API):
            for op in ops.values():
                assert op["security"] == [{"HTTPBearer": []}]
                assert "401" in op["responses"]
    feedback = spec["components"]["schemas"]["FeedbackInput"]
    assert feedback["additionalProperties"] is False
    assert "actor" not in feedback["properties"]
    json.dumps(spec)


def test_the_download_name_is_safe_whatever_the_session_id(http: Http) -> None:
    package = ok(http.client.get(f"{API}/{http.sid}/package", headers=ADA)).json()
    body = {"package": package | {"id": 'odd";name=x'}, "retry_key": "odd"}
    sid = ok(http.client.post(f"{API}/import", json=body, headers=ADA)).json()["id"]
    reply = http.client.get(f"{API}/{sid}/export", params={"format": "json"}, headers=ADA)
    assert (
        reply.headers["content-disposition"] == 'attachment; filename="review-odd__name_x-r1.json"'
    )


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/a b/feedback", {"version": 1, "retry_key": "k", "revision": 1, "item_id": "Q1"}),
        ("post", "/a b/sign", {"version": 1, "retry_key": "k", "revision": 1}),
        ("post", "/a b/change", {"version": 1, "retry_key": "k", "command": {"action": "x"}}),
        ("post", "/{sid}/" + "x" * 600, {"version": 1, "retry_key": "k"}),
        ("post", "/{sid}/feedback", {"version": 1, "revision": 1, "item_id": "Q1"}),
        ("get", "/{sid}/feedback?limit=201", None),
    ],
)
def test_every_refused_request_has_the_documented_problem_shape(
    http: Http, method: str, path: str, body: dict[str, object] | None
) -> None:
    url = f"{API}{path.replace('{sid}', http.sid)}"
    reply = http.client.request(method, url, json=body, headers=ADA)
    assert reply.status_code == 422, reply.text
    problem = ProblemBody.model_validate(reply.json())
    assert problem.recovery
    spec = http.client.get("/openapi.json").json()
    ref = spec["paths"][f"{API}/{{sid}}/feedback"]["post"]["responses"]["422"]
    assert ref["content"]["application/json"]["schema"]["$ref"].endswith("/ProblemBody")


def test_a_validation_problem_never_echoes_the_value_sent(http: Http) -> None:
    body = {"version": "secret-looking-value", "retry_key": "k", "revision": 1, "item_id": "Q1"}
    reply = http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=ADA)
    assert reply.status_code == 422
    assert "secret-looking-value" not in reply.text


HELPER = Actor(id="helper-agent", kind="agent")


def member(
    client: TestClient, actor: Actor, sid: str, version: int, who: str, role: str
) -> Response:
    body = {
        "version": version,
        "retry_key": f"grant-{who}-{role}",
        "command": {"action": "member", "data": {"id": who, "role": role}},
    }
    return client.post(f"{API}/{sid}/change", json=body, headers=bearer(actor))


def test_an_agent_opens_a_review_grants_a_human_reviewer_who_decides_and_signs(
    client: TestClient,
) -> None:
    body = {"content": guide().model_dump(mode="json"), "retry_key": "agent-opens"}
    made = ok(client.post(API, json=body, headers=bearer(AGENT))).json()
    sid = made["id"]
    assert made["members"] == {AGENT.id: "owner"}
    granted = member(client, AGENT, sid, made["version"], REVIEWER.id, "reviewer")
    replay = member(client, AGENT, sid, made["version"], REVIEWER.id, "reviewer")
    assert ok(granted).json() == ok(replay).json()
    version = granted.json()["version"]
    for who, role in ((HELPER.id, "editor"), (AGENT.id, "reviewer"), ("nobody.known", "reader")):
        refused = member(client, AGENT, sid, version, who, role)
        assert refused.status_code in {403, 422}, (who, refused.text)
        assert set(refused.json()) == {"detail", "recovery"}
    assert member(client, REVIEWER, sid, version, READER.id, "reader").status_code == 403
    publish = {"version": version, "retry_key": "pub", "data": {}}
    version = ok(client.post(f"{API}/{sid}/publish", json=publish, headers=bearer(AGENT))).json()[
        "version"
    ]
    for item_id in ("Q1", "Q2"):
        answer = {
            "version": version,
            "retry_key": item_id,
            "revision": 1,
            "item_id": item_id,
            "choice": "accept",
        }
        version = ok(client.post(f"{API}/{sid}/feedback", json=answer, headers=CLEO)).json()[
            "version"
        ]
    agent_answer = {
        "version": version,
        "retry_key": "ag",
        "revision": 1,
        "item_id": "Q1",
        "choice": "change",
    }
    assert (
        client.post(f"{API}/{sid}/feedback", json=agent_answer, headers=bearer(AGENT)).status_code
        == 403
    )
    sign = {"version": version, "retry_key": "sign", "revision": 1}
    assert client.post(f"{API}/{sid}/sign", json=sign, headers=bearer(AGENT)).status_code == 403
    signed = ok(client.post(f"{API}/{sid}/sign", json=sign, headers=CLEO)).json()
    assert signed["feedback"]["signatures"][0]["actor"]["id"] == REVIEWER.id


@pytest.mark.parametrize("headers", [{}, {"Authorization": authorization("unknown-token-value")}])
def test_a_stranger_with_an_invalid_body_gets_401_not_validation_detail(
    client: TestClient, headers: dict[str, str]
) -> None:
    for body in ({"content": "not a draft"}, None):
        reply = client.post(API, json=body, headers=headers)
        assert reply.status_code == 401
        assert "content" not in reply.text
    reply = client.post(
        API, content=b"{not json", headers=headers | {"Content-Type": "application/json"}
    )
    assert reply.status_code == 401


BACKLOG = SKILLS_ROOT / "review-start" / "examples" / "backlog-round-1.json"


def test_the_backlog_example_round_trips_over_http(client: TestClient) -> None:
    example = json.loads(BACKLOG.read_text())
    agent = bearer(AGENT)
    keys = iter(range(1000))

    def write(path: str, body: dict[str, JsonValue], headers: dict[str, str]) -> Response:
        sent = body | {"retry_key": f"k{next(keys)}"}
        return ok(client.post(f"{API}{path}", json=sent, headers=headers))

    def change(view: Response, action: str, data: JsonValue) -> Response:
        command: dict[str, JsonValue] = {"action": action, "data": data}
        body: dict[str, JsonValue] = {"version": view.json()["version"], "command": command}
        return write(f"/{sid}/change", body, agent)

    view = write("", {"content": example["content"]}, agent)
    sid = view.json()["id"]
    for who, role in example["grants"].items():
        view = change(view, "member", {"id": who, "role": role})
    for item in example["add_items"]:
        view = change(view, "add_item", item)
    view = write(f"/{sid}/publish", {"version": view.json()["version"], "data": {}}, agent)
    revision = ok(client.get(f"{API}/{sid}/revisions/1", headers=CLEO)).json()
    added = [item["id"] for item in example["add_items"]]
    assert [item["id"] for item in revision["content"]["items"]] == added
    before = ok(client.get(f"{API}/{sid}/readiness", params={"revision": 1}, headers=CLEO))
    assert before.json()["ready"] is False
    open_items = [b["item_id"] for b in before.json()["blockers"] if b["kind"] == "decision"]
    assert open_items
    for item_id in open_items:
        answer: dict[str, JsonValue] = {
            "version": view.json()["version"],
            "revision": 1,
            "item_id": item_id,
            "choice": "accept",
        }
        view = write(f"/{sid}/feedback", answer, CLEO)
    after = ok(client.get(f"{API}/{sid}/readiness", headers=CLEO)).json()
    assert "decision" not in {b["kind"] for b in after["blockers"]}
    assert client.get(f"{API}/{sid}/revisions/2", headers=CLEO).status_code == 404
    package = ok(client.get(f"{API}/{sid}/package", headers=ADA)).json()
    tampered = json.loads(json.dumps(package))
    tampered["feedback"]["events"][0]["revision"] = 9
    body = {"package": tampered | {"id": "copy-bad"}, "retry_key": "bad"}
    refused = client.post(f"{API}/import", json=body, headers=ADA)
    assert refused.status_code == 422
    assert "nothing was imported" in refused.json()["detail"]
    assert client.get(f"{API}/copy-bad", headers=ADA).status_code == 404
    copy = write("/import", {"package": package | {"id": "copy-good"}}, ADA).json()
    assert [e["choice"] for e in copy["feedback"]["events"]] == ["accept"] * len(open_items)
    assert ok(client.get(f"{API}/copy-good/readiness", headers=ADA)).json()["revision"] == 1


@pytest.mark.parametrize("sid", ["a/b", "a?b", "a#b", "a%2Fb", "a\\b", "a b"])
def test_an_id_that_is_not_a_plain_path_segment_is_refused(http: Http, sid: str) -> None:
    package = ok(http.client.get(f"{API}/{http.sid}/package", headers=ADA)).json()
    body = {"package": package | {"id": sid}, "retry_key": f"odd-{sid}"}
    refused = http.client.post(f"{API}/import", json=body, headers=ADA)
    assert refused.status_code == 422
    assert set(refused.json()) == {"detail", "recovery"}


ACTIONS = {
    "member",
    "publish",
    "revise",
    "archive",
    "reopen",
    "replace",
    "add_item",
    "patch_item",
    "reorder_items",
    "archive_item",
    "restore_item",
    "toggle_task",
    "discuss",
    "link",
    "unlink",
}


def test_openapi_describes_every_command_with_a_working_example(client: TestClient) -> None:
    defs = client.get("/openapi.json").json()["components"]["schemas"]

    def named(ref: str) -> dict[str, JsonValue]:
        return json.loads(json.dumps(defs[ref.rsplit("/", 1)[-1]]))

    command = named(defs["ChangeInput"]["properties"]["command"]["$ref"])
    mapping = json.loads(json.dumps(command["discriminator"]))["mapping"]
    assert set(mapping) == ACTIONS
    adapter: TypeAdapter[Alternative] = TypeAdapter(ChangeCommand)
    for target in set(mapping.values()):
        (example,) = json.loads(json.dumps(named(target)["examples"]))
        assert to_command(adapter.validate_python(example)).action == example["action"]
    data = json.loads(json.dumps(named("PatchItem")["properties"]))["data"]
    patch = named(data["$ref"]) if "$ref" in data else data
    assert patch["required"] == ["id"]
    assert not {"author", "provided"} & set(json.loads(json.dumps(patch["properties"])))


def test_an_unknown_command_is_422_naming_the_choices(http: Http) -> None:
    body = {"version": http.version, "retry_key": "u", "command": {"action": "delete", "data": {}}}
    refused = http.client.post(f"{API}/{http.sid}/change", json=body, headers=ADA)
    assert refused.status_code == 422
    assert "member" in refused.json()["detail"]
    assert (
        http.client.post(
            f"{API}/{http.sid}/delete",
            json={"version": http.version, "retry_key": "d", "data": {}},
            headers=ADA,
        ).status_code
        == 422
    )


FAILED_STATEMENT = (
    "INSERT INTO session_snapshots (sid, created_at) VALUES (%(sid)s, %(created_at)s)"
)


def database_down(*_: object, **__: object) -> NoReturn:
    raise ProgrammingError(
        FAILED_STATEMENT, {"sid": "leaky-sid-42"}, Exception('relation "x" does not exist')
    )


def test_a_database_failure_reaches_rest_clients_as_the_generic_problem(
    module: Module,
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "create", database_down)
    monkeypatch.setattr(service, "get", database_down)
    app = create_app(app_settings(), modules=(module,))
    with TestClient(app, raise_server_exceptions=False) as raw, capture_logs() as logged:
        created = raw.post(
            API, json={"content": guide().model_dump(mode="json"), "retry_key": "x"}, headers=ADA
        )
        read = raw.get(f"{API}/leaky-sid-42", headers=ADA)
    ids = []
    for reply in (created, read):
        assert reply.status_code == 500
        ids.append(generic_failure(**reply.json()))
        for leak in ("INSERT", "session_snapshots", "leaky-sid-42", "sqlalche.me", "relation"):
            assert leak not in reply.text
    assert ids[0] != ids[1]  # one opaque id per failure, also on its log line
    for error_id in ids:
        (entry,) = [e for e in logged if e.get("error_id") == error_id]
        assert entry["error_type"] == "sqlalchemy.exc.ProgrammingError"
        assert entry["statement"] == FAILED_STATEMENT  # the statement, never its parameters
    operations = sorted(e["operation"] for e in logged if e.get("error_id") in ids)
    endpoint = "review_sessions.modules.sessions.adapters.rest.build_router.<locals>"
    assert operations == [  # the route as code names it, not the path sent
        f"GET {endpoint}.get_session /v1/{{sid}}",
        f"POST {endpoint}.create_session /v1",
    ]
    assert "leaky-sid-42" not in str(logged)
    assert TOKEN[OWNER.id] not in str(logged)


def backlog_session(client: TestClient) -> str:
    """The backlog example opened by the agent, with its items, still a draft."""
    example = json.loads(BACKLOG.read_text())
    agent = bearer(AGENT)
    body = {"content": example["content"], "retry_key": "s0"}
    view = ok(client.post(API, json=body, headers=agent)).json()
    sid = view["id"]
    commands = [{"action": "member", "data": {"id": REVIEWER.id, "role": "reviewer"}}]
    commands += [{"action": "add_item", "data": item} for item in example["add_items"]]
    for n, command in enumerate(commands):
        body = {"version": view["version"], "retry_key": f"s{n + 1}", "command": command}
        view = ok(client.post(f"{API}/{sid}/change", json=body, headers=agent)).json()
    return sid


def test_items_search_by_filter_and_page_with_a_cursor(client: TestClient) -> None:
    sid = backlog_session(client)
    every = ok(client.get(f"{API}/{sid}/items", params={"limit": 2}, headers=CLEO)).json()
    assert (len(every["items"]), every["total"], every["next_cursor"]) == (2, 3, 2)
    rest = client.get(f"{API}/{sid}/items", params={"limit": 2, "cursor": 2}, headers=CLEO)
    assert ok(rest).json()["next_cursor"] is None
    ids = [i["id"] for i in every["items"]] + [i["id"] for i in rest.json()["items"]]
    assert len(set(ids)) == 3
    epics = ok(client.get(f"{API}/{sid}/items", params={"kind": "epic"}, headers=CLEO)).json()
    assert {i["kind"] for i in epics["items"]} == {"epic"}
    found = ok(client.get(f"{API}/{sid}/items", params={"text": "SIX STOPS"}, headers=CLEO)).json()
    assert [i["id"] for i in found["items"]] == ["I1"]
    for bad in (
        {"limit": 0},
        {"cursor": -1},
        {"text": "x" * 201},
        {"revision": 0},
        {"colour": "red"},
    ):
        assert client.get(f"{API}/{sid}/items", params=bad, headers=CLEO).status_code == 422, bad
    assert client.get(f"{API}/{sid}/items", params={"revision": 1}, headers=CLEO).status_code == 404
    assert client.get(f"{API}/{sid}/items", headers=bearer(OUTSIDER)).status_code == 403
    assert client.get(f"{API}/{sid}/items").status_code == 401


BAD_IDS = ["a\x00b", "a b", "a%b", "x" * 129]
READ_ROUTES = [
    "/{sid}",
    "/{sid}/feedback",
    "/{sid}/history",
    "/{sid}/impacts",
    "/{sid}/readiness",
    "/{sid}/items",
    "/{sid}/recoveries",
    "/{sid}/package",
    "/{sid}/export",
    "/{sid}/revisions/1",
    "/{sid}/records/Q1",
]


@pytest.mark.parametrize("route", READ_ROUTES)
@pytest.mark.parametrize("bad", BAD_IDS)
def test_every_read_refuses_an_id_that_is_not_a_plain_segment(
    client: TestClient, route: str, bad: str
) -> None:
    reply = client.get(API + route.replace("{sid}", quote(bad, safe="")), headers=ADA)
    assert reply.status_code == 422, reply.text
    assert set(reply.json()) == {"detail", "recovery"}


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_record_id_that_is_not_a_plain_segment_is_refused(http: Http, bad: str) -> None:
    reply = http.client.get(f"{API}/{http.sid}/records/{quote(bad, safe='')}", headers=ADA)
    assert reply.status_code == 422, reply.text


def test_framework_refusals_use_the_problem_shape(client: TestClient) -> None:
    for reply, status in (
        (client.get("/api/sessions/v1/a/b/c/d", headers=ADA), 404),
        (client.delete(API, headers=ADA), 405),
    ):
        assert reply.status_code == status
        assert set(reply.json()) == {"detail", "recovery"}
        assert reply.json()["recovery"]


def test_the_configured_log_pipeline_keeps_no_token_parameter_or_message(
    module: Module,
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """The real JSON pipeline (with its traceback renderer) never sees the frames' locals."""
    monkeypatch.setattr(service, "create", database_down)
    app = create_app(app_settings(), modules=(module,))
    content = guide().model_dump(mode="json") | {"title": USER_CONTENT}
    with TestClient(app) as raw:  # raises if anything propagated past the containment
        observability.configure(service="review-sessions-test", json=True)
        reply = raw.post(API, json={"content": content, "retry_key": "x"}, headers=ADA)
    assert reply.status_code == 500
    error_id = generic_failure(**reply.json())
    written = "".join(capfd.readouterr())
    assert f'"error_id": "{error_id}"' in written
    for secret in (TOKEN[OWNER.id], USER_CONTENT, "leaky-sid-42", "does not exist"):
        assert secret not in written


def test_toggle_task_over_rest_checks_the_line_the_client_saw(client: TestClient) -> None:
    """The backlog journey's J5: ``line`` reaches the domain, and a stale line is refused."""
    http = Http(client)
    http.create()
    body = "Steps:\n- [ ] Check the lift\r\n- [ ] Check the stairs"
    http.change("add_item", {"id": "T1", "kind": "task", "title": "Checks", "body": body})
    stale = {"id": "T1", "index": 1, "line": "- [ ] Check the lift"}
    refused = client.post(
        f"{API}/{http.sid}/change",
        json={
            "version": http.version,
            "retry_key": "t1",
            "command": {"action": "toggle_task", "data": stale},
        },
        headers=ADA,
    )
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Task line does not match: refresh and toggle again"
    seen: dict[str, object] = {"id": "T1", "index": 0, "line": "- [ ] Check the lift\r"}
    toggled = http.change("toggle_task", seen).json()
    (item,) = [i for i in toggled["content"]["items"] if i["id"] == "T1"]
    assert item["body"] == "Steps:\n- [x] Check the lift\r\n- [ ] Check the stairs"


def corrupt_row(*_: object, **__: object) -> NoReturn:
    """A stored row that no longer validates: a fault, never the caller's mistake."""
    Session.model_validate({"id": "stored-row-secret", "version": "not-a-number"})
    raise AssertionError  # unreachable: the row above never validates


def missing_key(*_: object, **__: object) -> NoReturn:
    key = "stored-row-secret"
    raise KeyError(key)


@pytest.mark.parametrize("fault", [corrupt_row, missing_key])
def test_a_fault_inside_a_use_case_is_the_logged_generic_500(
    module: Module, service: Service, monkeypatch: pytest.MonkeyPatch, fault: object
) -> None:
    """Only the documented errors are translated; a builtin one is a server fault."""
    monkeypatch.setattr(service, "get", fault)
    app = create_app(app_settings(), modules=(module,))
    with TestClient(app, raise_server_exceptions=False) as raw, capture_logs() as logged:
        reply = raw.get(f"{API}/museum", headers=ADA)
    assert reply.status_code == 500
    error_id = generic_failure(**reply.json())
    assert "stored-row-secret" not in reply.text
    (entry,) = [e for e in logged if e.get("error_id") == error_id]
    assert entry["error_type"] in {
        "pydantic_core._pydantic_core.ValidationError",
        "builtins.KeyError",
    }
    assert "stored-row-secret" not in str(logged)


def test_an_agent_owner_only_adds_or_strictly_widens_a_humans_role(client: TestClient) -> None:
    """Roles are not a ladder: reader → editor → owner, but no change to a reviewer."""
    agent = bearer(AGENT)
    view = ok(
        client.post(
            API, json={"content": guide().model_dump(mode="json"), "retry_key": "a"}, headers=agent
        )
    ).json()
    sid, keys = view["id"], iter(range(100))

    def member(who: str, role: str | None) -> Response:
        nonlocal view
        command = {"action": "member", "data": {"id": who, "role": role}}
        body = {"version": view["version"], "retry_key": f"m{next(keys)}", "command": command}
        reply = client.post(f"{API}/{sid}/change", json=body, headers=agent)
        if reply.status_code == 200:
            view = reply.json()
        return reply

    for role in ("reader", "editor", "owner"):
        assert ok(member(READER.id, role)).json()["members"][READER.id] == role
    ok(member(REVIEWER.id, "reviewer"))
    for role in ("owner", "editor", "reader", None):  # a raise, a sideways move, lowering, removal
        refused = member(REVIEWER.id, role)
        assert refused.status_code == 403, (role, refused.text)
        assert set(refused.json()) == {"detail", "recovery"}
    for role in ("reviewer", "editor", None):  # a human owner is never changed by an agent
        assert member(READER.id, role).status_code == 403
    assert view["members"][REVIEWER.id] == "reviewer"


@pytest.mark.parametrize(
    "command",
    [
        {"action": "Secret-Tag-<script>", "data": {}},
        {"action": "toggle_task", "data": {"id": "T1", "index": 0, "Secret Key <b>": 1}},
    ],
)
def test_a_refused_command_never_echoes_what_was_sent(client: TestClient, command: object) -> None:
    """Neither a wrong kind nor an unknown key comes back in the problem."""
    http = Http(client)
    http.create()
    body = {"version": http.version, "retry_key": "echo", "command": command}
    reply = client.post(f"{API}/{http.sid}/change", json=body, headers=ADA)
    assert reply.status_code == 422
    assert "Secret" not in reply.text
    assert "<" not in reply.json()["detail"].replace("<field>", "")
    via_action = client.post(
        f"{API}/{http.sid}/Secret-Tag",
        json={"version": http.version, "retry_key": "e2"},
        headers=ADA,
    )
    assert via_action.status_code == 422
    assert "Secret" not in via_action.text


@pytest.mark.parametrize(
    "model", [CreateInput, ImportInput, FeedbackInput, SignInput, ActionInput, ChangeInput]
)
def test_every_input_example_is_valid(model: type[BaseModel]) -> None:
    """What OpenAPI and MCP show as an example is a request the model accepts."""
    examples = model.model_json_schema().get("examples")
    assert isinstance(examples, list)
    assert examples
    for example in examples:
        model.model_validate(example)


def test_the_create_and_import_examples_run(client: TestClient) -> None:
    (create,) = CreateInput.model_json_schema()["examples"]
    assert ok(client.post(API, json=create, headers=ADA)).json()["version"] == 1
    (imported,) = ImportInput.model_json_schema()["examples"]
    view = ok(client.post(f"{API}/import", json=imported, headers=ADA)).json()
    assert view["content"]["title"] == "Gallery audio guide"


def test_openapi_and_mcp_type_the_package_and_the_report(client: TestClient) -> None:
    """Export, import and the quality report are typed, not free-form objects."""
    spec = client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    export = spec["paths"][f"{API}/{{sid}}/package"]["get"]["responses"]["200"]
    assert export["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Package"
    }
    assert "$ref" in json.dumps(schemas["ImportInput"]["properties"]["package"])
    report = json.dumps(schemas["SessionView"]["properties"]["report"])
    assert "QualityReport" in report
    assert set(schemas["QualityReport"]["properties"]) == {
        "items",
        "totals",
        "milestones",
        "diagnostics",
    }


def identityless_package() -> dict[str, JsonValue]:
    """The import example with one item that carries no id, created_at or updated_at."""
    (example,) = ImportInput.model_json_schema()["examples"]
    package = json.loads(json.dumps(example["package"]))
    package["id"] = "identityless"
    package["content"]["items"] = [{"kind": "task", "title": "No identity"}]
    return package


def test_an_item_without_its_identity_is_refused_not_invented(client: TestClient) -> None:
    body = {"package": identityless_package(), "retry_key": "no-identity"}
    reply = client.post(f"{API}/import", json=body, headers=ADA)
    assert reply.status_code == 422
    assert "must carry their id, created_at and updated_at" in reply.json()["detail"]


def package_without_event_ids(http: Http) -> dict[str, JsonValue]:
    """An exported package whose feedback events omit their (optional) ids."""
    http.track(http.feedback(CLEO, item_id="Q1", choice="accept"))
    package = ok(http.client.get(f"{API}/{http.sid}/package", headers=ADA)).json()
    for event in package["feedback"]["events"]:
        event.pop("id")
    package["id"] = "no-event-ids"
    return package


def test_an_identical_import_retry_returns_the_same_session(http: Http) -> None:
    """Nothing the server would fill in per request is fingerprinted: a retry is the import."""
    body = {"package": package_without_event_ids(http), "retry_key": "same-import"}
    first = ok(http.client.post(f"{API}/import", json=body, headers=ADA)).json()
    again = ok(http.client.post(f"{API}/import", json=body, headers=ADA)).json()
    assert (again["id"], again["version"]) == (first["id"], first["version"])


def test_every_route_documents_the_generic_500(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    operations = [
        op for name, path in paths.items() if name.startswith("/api/") for op in path.values()
    ]
    assert operations
    for operation in operations:
        assert operation["responses"]["500"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ProblemBody"
        }


def test_a_401_says_what_went_wrong_and_then_what_to_do(client: TestClient) -> None:
    body = client.get(API).json()
    assert body["detail"] != body["recovery"]
    assert "Bearer" in body["recovery"]


@pytest.mark.parametrize("day", ["2026-13-45", "2026-02-30", 1_777_777_777, "2026-4-30"])
def test_an_exception_date_is_a_real_calendar_day(day: object) -> None:
    record = {"item_id": "Q2", "owner": "ada.owner", "reason": "r", "scope": "s"}
    with pytest.raises(ValidationError):
        ExceptionRecord.model_validate(record | {"date": day})
    kept = ExceptionRecord.model_validate(record | {"date": "2026-04-30"})
    assert kept.model_dump(mode="json")["date"] == "2026-04-30"


def dotted_packages() -> list[tuple[str, dict[str, JsonValue]]]:
    """The import example with "." or ".." as the session id, or as a record id."""
    (example,) = ImportInput.model_json_schema()["examples"]
    found: list[tuple[str, dict[str, JsonValue]]] = []
    for dots in (".", ".."):
        session = json.loads(json.dumps(example["package"]))
        session["id"] = dots
        found.append((f"session {dots}", session))
        record = json.loads(json.dumps(example["package"]))
        record["id"] = f"dotted-card{len(dots)}"
        for content in (record["content"], *(p["content"] for p in record["past"])):
            content["cards"][0]["id"] = dots
        found.append((f"card {dots}", record))
    return found


@pytest.mark.parametrize(("case", "package"), dotted_packages())
def test_a_dot_segment_id_is_never_imported(
    client: TestClient, case: str, package: dict[str, JsonValue]
) -> None:
    """A supported client cannot open "." or ".." as a path segment, so none is stored."""
    body = {"package": package, "retry_key": f"dots-{case}"}
    reply = client.post(f"{API}/import", json=body, headers=ADA)
    assert reply.status_code == 422, case
    assert ok(client.get(API, headers=ADA)).json()["sessions"] == []


@pytest.mark.parametrize("dots", ["%2E", "%2E%2E"])
def test_a_dot_segment_record_id_is_refused(http: Http, dots: str) -> None:
    reply = http.client.get(f"{API}/{http.sid}/records/{dots}", headers=ADA)
    assert reply.status_code == 422
    assert "cannot be . or .." in reply.json()["detail"]


def test_each_conflict_names_its_own_next_step(http: Http) -> None:
    """A 409's recovery fits its kind; only a stale version is told to reload and re-apply."""
    for item_id in ("Q1", "Q2"):
        http.track(http.feedback(CLEO, item_id=item_id, choice="accept"))
    sign = {"version": http.version, "retry_key": http.key(), "revision": 1}
    http.track(http.client.post(f"{API}/{http.sid}/sign", json=sign, headers=CLEO))
    again = sign | {"version": http.version, "retry_key": http.key()}
    twice = http.client.post(f"{API}/{http.sid}/sign", json=again, headers=CLEO)
    assert twice.status_code == 409
    assert twice.json()["recovery"].startswith("Nothing to do: your signature stands.")
    final = http.feedback(CLEO, item_id="Q1", choice="defer")
    assert final.status_code == 409
    assert final.json()["recovery"].startswith("Comment instead")
    closed = http.feedback(CLEO, item_id="Q1", comment="Later.", revision=2)
    assert closed.status_code == 409
    assert closed.json()["recovery"].startswith("Reload the session and act on its latest")
    anchor = {"field": "body", "start": 0, "end": 3, "quote": "zzz"}
    moved = http.feedback(CLEO, item_id="Q1", comment="Here.", anchor=anchor)
    assert moved.status_code == 409
    assert moved.json()["recovery"].startswith("Re-read the item and re-select")
    body = {"version": 1, "retry_key": http.key(), "revision": 1, "item_id": "Q1", "comment": "x"}
    lost = http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO)
    assert lost.status_code == 409
    assert lost.json()["recovery"].startswith("Reload the session and re-apply your change")
    retried = body | {"version": http.version}
    ok(http.client.post(f"{API}/{http.sid}/feedback", json=retried, headers=CLEO))
    settled = ok(http.client.get(f"{API}/{http.sid}/recoveries", headers=CLEO)).json()
    assert settled["recoveries"] == []  # the step the recovery names leaves nothing kept


def test_an_import_collision_names_its_own_next_step(client: TestClient) -> None:
    (example,) = ImportInput.model_json_schema()["examples"]
    ok(client.post(f"{API}/import", json=example, headers=ADA))
    again = example | {"retry_key": "another-import"}
    collided = client.post(f"{API}/import", json=again, headers=ADA)
    assert collided.status_code == 409
    assert collided.json()["recovery"].startswith("A session with this ID already exists: read it.")


def test_a_reused_retry_key_names_its_own_next_step(http: Http) -> None:
    body = {"version": http.version, "retry_key": "k", "revision": 1, "item_id": "Q1"}
    ok(http.client.post(f"{API}/{http.sid}/feedback", json=body | {"comment": "A"}, headers=CLEO))
    reused = http.client.post(
        f"{API}/{http.sid}/feedback", json=body | {"comment": "B"}, headers=CLEO
    )
    assert reused.status_code == 409
    assert reused.json()["recovery"].startswith(
        "A write under this retry key already committed: find out"
    )


def test_every_openapi_response_example_is_a_valid_response(client: TestClient) -> None:
    """Each documented response example validates as what that route returns (issue 8 CH3)."""
    spec = client.get("/openapi.json").json()
    view_ref = {"$ref": "#/components/schemas/SessionView"}
    views = 0
    for path, methods in spec["paths"].items():
        if not path.startswith("/api/"):
            continue
        for method, operation in methods.items():
            for status, response in operation["responses"].items():
                content = response.get("content", {}).get("application/json", {})
                example = content.get("example")
                if status == "204":  # no content, so nothing to show
                    continue
                if status == "200":
                    if content.get("schema") == view_ref:
                        assert example is not None, (method, path)
                        SessionView.model_validate(example)
                        views += 1
                    continue
                assert example is not None, (method, path, status)
                body = ProblemBody.model_validate(example)
                assert body.recovery == RECOVERY[int(status)], (method, path, status)
    assert views >= 7  # create, import, read, feedback, sign, change and an action


def test_an_author_dismisses_only_their_own_kept_change(http: Http) -> None:
    stale = http.version
    http.track(http.feedback(CLEO, item_id="S1", comment="first"))
    body = {"version": stale, "retry_key": "late", "revision": 1, "item_id": "S1", "comment": "x"}
    assert (
        http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO).status_code == 409
    )
    url = f"{API}/{http.sid}/recoveries"
    (kept,) = ok(http.client.get(url, headers=CLEO)).json()["recoveries"]
    assert http.client.delete(f"{url}/{kept['id']}", headers=ADA).status_code == 404  # not hers
    assert http.client.delete(f"{url}/%2E", headers=CLEO).status_code == 422
    gone = http.client.delete(f"{url}/{kept['id']}", headers=CLEO)
    assert gone.status_code == 204
    assert not gone.content
    assert ok(http.client.get(url, headers=CLEO)).json()["recoveries"] == []
    assert http.client.delete(f"{url}/{kept['id']}", headers=CLEO).status_code == 404


SURROGATE = "valid Unicode: no unpaired surrogates"


@pytest.mark.parametrize("where", ["value", "key"])
def test_a_lone_surrogate_arrives_over_rest_and_is_refused(http: Http, where: str) -> None:
    """JSON allows a lone \\ud800 escape, so REST can carry one; it is refused as received."""
    data = '{"id": "T1", "kind": "task", "title": "Lift \\ud800"}'
    if where == "key":
        data = '{"id": "T1", "kind": "task", "title": "Lift", "\\ud800": 1}'
    raw = (
        f'{{"version": {http.version}, "retry_key": "s-{where}", '
        f'"command": {{"action": "add_item", "data": {data}}}}}'
    )
    reply = http.client.post(
        f"{API}/{http.sid}/change",
        content=raw.encode(),
        headers=ADA | {"Content-Type": "application/json"},
    )
    assert reply.status_code == 422
    assert SURROGATE in reply.json()["detail"]


HUGE = 10**20  # past any count the service keeps (MAX_COUNT) and past a 64-bit column


@pytest.mark.parametrize(
    "fields",
    [
        {"version": HUGE},
        {"revision": HUGE},
        {"notes_seq": HUGE, "private": True},
        {"anchor": {"field": "body", "start": 0, "end": HUGE, "quote": "Use"}},
    ],
)
def test_an_oversized_number_in_feedback_is_the_callers_422(
    http: Http, fields: dict[str, object]
) -> None:
    body = {"version": http.version, "retry_key": "huge", "revision": 1, "item_id": "Q1"}
    reply = http.client.post(
        f"{API}/{http.sid}/feedback", json=body | {"comment": "x"} | fields, headers=CLEO
    )
    assert reply.status_code == 422, reply.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/sign", {"version": 1, "retry_key": "h", "revision": HUGE}),
        ("post", "/publish", {"version": HUGE, "retry_key": "h"}),
        (
            "post",
            "/change",
            {"version": HUGE, "retry_key": "h", "command": {"action": "revise", "data": {}}},
        ),
        ("get", f"/revisions/{HUGE}", None),
        ("get", f"/readiness?revision={HUGE}", None),
        ("get", f"/history?cursor={HUGE}", None),
    ],
)
def test_an_oversized_number_anywhere_is_the_callers_422(
    http: Http, method: str, path: str, body: dict[str, object] | None
) -> None:
    url = f"{API}/{http.sid}{path}"
    reply = http.client.request(method, url, json=body, headers=ADA)
    assert reply.status_code == 422, reply.text


def test_a_refusal_no_role_can_lift_names_the_human_step(http: Http) -> None:
    """An agent is told who must act; a human without the role is told to ask for it."""
    http.change("member", {"id": AGENT.id, "role": "editor"})
    sign = {"version": http.version, "retry_key": "a-sign", "revision": 1}
    agent_sign = http.client.post(f"{API}/{http.sid}/sign", json=sign, headers=bearer(AGENT))
    assert agent_sign.status_code == 403
    assert agent_sign.json()["recovery"].startswith("Ask a human reviewer to sign")
    agent_decides = http.feedback(bearer(AGENT), item_id="Q1", choice="accept")
    assert agent_decides.status_code == 403
    assert agent_decides.json()["recovery"].startswith("Send the same text as a comment")
    reader_decides = http.feedback(bearer(READER), item_id="Q1", choice="accept")
    assert reader_decides.status_code == 403
    assert reader_decides.json()["recovery"] == RECOVERY[403]  # a role would let them


def test_a_stale_write_reapplied_under_its_key_lands_once_and_settles(http: Http) -> None:
    """The stale-version recovery's step, end to end: 409 and kept, then the same key at the
    latest version applies once, is not refused as a reused key, and leaves nothing kept."""
    stale = http.version
    http.track(http.feedback(CLEO, item_id="S1", comment="first"))
    body = {
        "version": stale,
        "retry_key": "same",
        "revision": 1,
        "item_id": "Q1",
        "comment": "late",
    }
    url = f"{API}/{http.sid}/feedback"
    refused = http.client.post(url, json=body, headers=CLEO)
    assert refused.status_code == 409
    assert refused.json()["detail"].startswith("Version conflict:")  # what clients match on
    recoveries = f"{API}/{http.sid}/recoveries"
    assert len(ok(http.client.get(recoveries, headers=CLEO)).json()["recoveries"]) == 1
    latest = body | {"version": http.version}
    first = ok(http.client.post(url, json=latest, headers=CLEO)).json()
    again = ok(http.client.post(url, json=latest, headers=CLEO)).json()  # a retry: one effect
    assert again == first
    late = [e for e in first["feedback"]["events"] if e.get("comment") == "late"]
    assert len(late) == 1
    assert ok(http.client.get(recoveries, headers=CLEO)).json()["recoveries"] == []


# Every query parameter a REST route takes. Values are dropped from the access log whatever
# they are; "text" is the only one that carries the caller's content. Review a new one here.
QUERY_PARAMETERS = {
    "archived",
    "cursor",
    "format",
    "item_id",
    "kind",
    "label",
    "limit",
    "milestone",
    "revision",
    "scope",
    "status",
    "text",
}


def test_every_query_parameter_is_known(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    found = {
        parameter["name"]
        for methods in spec["paths"].values()
        for operation in methods.values()
        for parameter in operation.get("parameters", [])
        if parameter["in"] == "query"
    }
    assert found == QUERY_PARAMETERS


def test_the_documented_409_is_what_a_stale_write_gets(http: Http) -> None:
    """OpenAPI's 409 example is the pair the server sends for a stale version, word for word."""
    spec = http.client.get("/openapi.json").json()
    documented = spec["paths"][f"{API}/{{sid}}/feedback"]["post"]["responses"]["409"]
    example = documented["content"]["application/json"]["example"]
    stale = http.version
    http.track(http.feedback(CLEO, item_id="S1", comment="first"))
    body = {
        "version": stale,
        "retry_key": "doc-409",
        "revision": 1,
        "item_id": "Q1",
        "comment": "x",
    }
    sent = http.client.post(f"{API}/{http.sid}/feedback", json=body, headers=CLEO)
    assert sent.status_code == 409
    assert sent.json() == example


def test_a_non_finite_number_in_custom_is_refused_over_rest(http: Http) -> None:
    """JSON can spell a number past a double (1e400): it never reaches a stored session."""
    raw = (
        f'{{"version": {http.version}, "retry_key": "inf-1", "command": {{"action": "add_item",'
        ' "data": {"id": "T1", "kind": "task", "title": "Lift", "custom": {"x": 1e400}}}}'
    )
    reply = http.client.post(
        f"{API}/{http.sid}/change",
        content=raw.encode(),
        headers=ADA | {"Content-Type": "application/json"},
    )
    assert reply.status_code == 422, reply.text
    assert set(reply.json()) == {"detail", "recovery"}
    assert reply.json()["detail"].endswith("custom.dict.x.float: Input should be a finite number.")
    after = http.client.get(f"{API}/{http.sid}", headers=ADA).json()
    assert after["version"] == http.version


def test_a_body_that_is_not_json_gets_the_documented_400(http: Http) -> None:
    spec = http.client.get("/openapi.json").json()
    documented = spec["paths"][f"{API}/{{sid}}/feedback"]["post"]["responses"]["400"]
    example = documented["content"]["application/json"]["example"]
    sent = http.client.post(
        f"{API}/{http.sid}/feedback",
        content=b"\xff",
        headers=ADA | {"Content-Type": "application/json"},
    )
    assert (sent.status_code, sent.json()) == (400, example)


# Every status the app answers with: a refusal of the framework, a module or the body bound.
EMITTED = {400, 401, 403, 404, 405, 409, 413, 422, 500}


def test_every_status_the_app_emits_has_its_own_documented_next_step(http: Http) -> None:
    assert RECOVERY.keys() >= EMITTED
    assert len(set(RECOVERY.values())) == len(RECOVERY)  # no status borrows another's advice
    spec = http.client.get("/openapi.json").json()
    documented = {
        int(code)
        for path in spec["paths"].values()
        for operation in path.values()
        for code in operation.get("responses", {})
        if code[0] in "45"
    }
    assert documented <= RECOVERY.keys()
    assert documented == EMITTED - {405}  # 405 is the framework's, for a route's other methods


@pytest.mark.anyio
async def test_a_status_with_no_entry_gets_neutral_advice() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    reply = await http_problem_response(request, StarletteHTTPException(418, "Teapot."))
    assert json.loads(bytes(reply.body)) == {"detail": "Teapot.", "recovery": UNLISTED_RECOVERY}
    assert UNLISTED_RECOVERY not in RECOVERY.values()


def test_a_request_with_many_faults_names_a_few_and_counts_the_rest(http: Http) -> None:
    """The 422 stays small however many fields are wrong, and echoes none of their names."""
    faults = {f"k{i}": i for i in range(1_000)}
    body = {"version": http.version, "retry_key": "many", "data": {"id": "x", **faults}}
    sent = http.client.post(f"{API}/{http.sid}/member", json=body, headers=ADA)
    assert sent.status_code == 422
    detail = sent.json()["detail"]
    assert len(detail) < 1_000
    assert detail.endswith("; and 996 more.")
    assert "k999" not in detail


def test_a_human_editors_choice_is_403_and_an_owners_is_recorded(http: Http) -> None:
    http.change("member", {"id": EDITOR.id, "role": "editor"})
    before = ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()
    refused = http.feedback(bearer(EDITOR), item_id="Q1", choice="accept")
    assert refused.status_code == 403
    assert "Only a human owner or reviewer records a decision" in refused.json()["detail"]
    assert ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json() == before
    http.track(http.feedback(ADA, item_id="Q1", choice="accept"))
    impacts = ok(http.client.get(f"{API}/{http.sid}/impacts", headers=ADA)).json()
    assert {i["item_id"]: i["status"] for i in impacts["items"]}["Q1"] == "current"


ROUTES: dict[str, tuple[str, str]] = {
    "create_session": ("post", ""),
    "change_session": ("post", "/{sid}/change"),
    "apply_action": ("post", "/{sid}/{action}"),
    "record_feedback": ("post", "/{sid}/feedback"),
    "read_impacts": ("get", "/{sid}/impacts"),
    "get_session": ("get", "/{sid}"),
    "export_package": ("get", "/{sid}/package"),
    "import_package": ("post", "/import"),
}


@pytest.mark.anyio
async def test_the_museum_round_trips_over_http_alone(client: TestClient) -> None:
    """Draft, edit, impacts, export and a clean import, all over REST: no field is lost."""
    headers = {"ada": ADA, "cleo": CLEO}

    async def send(who: str, operation: str, body: Body) -> Body:
        method, path = ROUTES[operation]
        sent = {k: v for k, v in body.items() if k not in {"sid", "action", "feedback"}}
        url = API + path.format(sid=body.get("sid", ""), action=body.get("action", ""))
        if operation == "apply_action":
            sent["data"] = {}
        if isinstance(feedback := body.get("feedback"), dict):
            sent = feedback
        if method == "get":
            reply = ok(client.get(url, headers=headers[who]))
        else:
            reply = ok(client.post(url, json=sent, headers=headers[who]))
        found = reply.json()
        assert isinstance(found, dict)
        return found

    await round_trip(send)


@pytest.mark.parametrize(
    ("path", "named"),
    [
        ("/a b", "sid"),
        ("/{sid}/records/a b", "record_id"),
        ("/a b/records/a b", "sid"),
    ],
)
def test_a_malformed_id_names_its_parameter(http: Http, path: str, named: str) -> None:
    """Even on a GET with no body; with two IDs, the refusal says which one is wrong."""
    refused = http.client.get(API + path.format(sid=http.sid), headers=ADA)
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail.startswith(f"Invalid request: {named}: ")
    assert "body" not in detail


def test_a_malformed_recovery_id_names_its_parameter(http: Http) -> None:
    refused = http.client.delete(f"{API}/{http.sid}/recoveries/a b", headers=ADA)
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("Invalid request: recovery_id: ")


def test_the_published_cursor_bound_is_the_one_the_service_accepts(http: Http) -> None:
    """One bound: the schema publishes it, and a cursor past it is refused naming it."""
    schema = http.client.get("/openapi.json").json()
    listed = schema["paths"][API]["get"]["parameters"]
    (cursor,) = [p for p in listed if p["name"] == "cursor"]
    assert cursor["schema"]["maximum"] == MAX_CURSOR
    assert (
        ok(http.client.get(API, params={"cursor": MAX_CURSOR}, headers=ADA)).json()["sessions"]
        == []
    )
    refused = http.client.get(API, params={"cursor": MAX_CURSOR + 1}, headers=ADA)
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("Invalid request: query.cursor: ")
    assert f"{MAX_CURSOR}" in refused.json()["detail"]


def test_every_paged_route_publishes_the_cursor_bound(http: Http) -> None:
    """Every REST route that takes a cursor publishes the one bound the service accepts."""
    paths = http.client.get("/openapi.json").json()["paths"]
    bounds = {
        f"{method.upper()} {path}": param["schema"].get("maximum")
        for path, operations in paths.items()
        for method, operation in operations.items()
        for param in operation.get("parameters", [])
        if param["name"] == "cursor"
    }
    assert len(bounds) >= 4, bounds
    assert bounds == dict.fromkeys(bounds, MAX_CURSOR)


def test_the_item_search_takes_the_bound_and_refuses_past_it(http: Http) -> None:
    """Not only published: the item search accepts MAX_CURSOR and refuses one past it."""
    items = f"{API}/{http.sid}/items"
    assert (
        ok(http.client.get(items, params={"cursor": MAX_CURSOR}, headers=ADA)).json()["items"] == []
    )
    refused = http.client.get(items, params={"cursor": MAX_CURSOR + 1}, headers=ADA)
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("Invalid request: query.cursor: ")
    assert f"{MAX_CURSOR}" in refused.json()["detail"]


def test_the_module_docstring_points_at_the_documented_status_sets() -> None:
    """It names the sets rather than copying them, so it cannot list fewer than a route does."""
    doc = rest_module.__doc__ or ""
    assert "``READ``" in doc
    assert "``WRITE``" in doc
    assert not re.search(r"\b[45]\d\d\b", doc)
    assert set(rest_module.READ) | set(rest_module.WRITE) <= set(RECOVERY)


def test_a_resend_with_reordered_keys_is_a_reused_retry_key(http: Http) -> None:
    """Key order in a free-form field is part of the input a retry key names."""
    data = {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}}
    body = {"version": http.version, "retry_key": http.key(), "command": {"action": "add_item"}}
    url = f"{API}/{http.sid}/change"
    first = http.client.post(
        url, json=body | {"command": {"action": "add_item", "data": data}}, headers=ADA
    )
    assert first.status_code == 200
    again = http.client.post(
        url, json=body | {"command": {"action": "add_item", "data": data}}, headers=ADA
    )
    assert again.json() == first.json()
    reordered = data | {"custom": {"b": 2, "a": 1}}
    refused = http.client.post(
        url, json=body | {"command": {"action": "add_item", "data": reordered}}, headers=ADA
    )
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Retry key was used with different input"
    assert refused.json()["recovery"].startswith(
        "A write under this retry key already committed: find out"
    )


def test_a_typed_command_resent_with_its_data_keys_reordered_replays(http: Http) -> None:
    """A membership command's ``data`` is parsed into its fields: their order is not input."""
    body = {"version": http.version, "retry_key": http.key()}
    url = f"{API}/{http.sid}/change"
    data = {"id": EDITOR.id, "role": "editor"}
    first = http.client.post(
        url, json=body | {"command": {"action": "member", "data": data}}, headers=ADA
    )
    assert first.status_code == 200
    swapped = {"role": "editor", "id": EDITOR.id}
    again = http.client.post(
        url, json=body | {"command": {"data": swapped, "action": "member"}}, headers=ADA
    )
    assert again.status_code == 200
    assert again.json() == first.json()


def resend(http: Http, key: str, command: dict[str, object]) -> Response:
    """One change at the tracked version under ``key``, without tracking its result."""
    body = {"version": http.version, "retry_key": key, "command": command}
    return http.client.post(f"{API}/{http.sid}/change", json=body, headers=ADA)


def test_a_replace_resent_reordered_replays_but_not_inside_an_items_custom(http: Http) -> None:
    """Replace's content is parsed, but an echoed item's free-form ``custom`` is as sent."""
    http.action("revise")
    http.change("add_item", {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}})
    content = ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["content"]
    content["cards"][0]["body"] = "Changed once."
    first = resend(http, "replace", {"action": "replace", "data": content})
    assert first.status_code == 200
    cards = [{key: card[key] for key in reversed(list(card))} for card in content["cards"]]
    reordered = {key: content[key] for key in reversed(list(content))} | {"cards": cards}
    again = resend(http, "replace", {"action": "replace", "data": reordered})
    assert again.status_code == 200
    assert again.json() == first.json()
    items = [item | {"custom": {"b": 2, "a": 1}} for item in content["items"]]
    refused = resend(http, "replace", {"action": "replace", "data": content | {"items": items}})
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Retry key was used with different input"


def test_an_item_command_resent_with_its_own_keys_swapped_replays_over_rest(http: Http) -> None:
    """An item command's own fields are compared by content over REST too (issue 37, O1)."""
    data = {"id": "T2", "kind": "task", "title": "y"}
    first = resend(http, "add-order", {"action": "add_item", "data": data})
    assert first.status_code == 200
    swapped = {"title": "y", "id": "T2", "kind": "task"}
    again = resend(http, "add-order", {"action": "add_item", "data": swapped})
    assert (again.status_code, again.json()) == (200, first.json())


def test_an_action_route_resent_with_its_data_keys_reordered_replays(http: Http) -> None:
    """POST /{sid}/{action} declares ``data`` free-form but parses it as the change route does."""
    url = f"{API}/{http.sid}/member"
    body = {"version": http.version, "retry_key": "action-order"}
    first = http.client.post(
        url, json=body | {"data": {"id": EDITOR.id, "role": "editor"}}, headers=ADA
    )
    assert first.status_code == 200
    swapped = {"data": {"role": "editor", "id": EDITOR.id}}
    again = http.client.post(url, json=swapped | body, headers=ADA)
    assert again.status_code == 200
    assert again.json() == first.json()


def test_a_typed_command_sent_with_an_explicit_null_default_is_the_same_request(
    http: Http,
) -> None:
    """A field whose default is null, sent as null, is the field left out (issue 37, O1)."""
    http.change("add_item", {"id": "T3", "kind": "task", "title": "a"})
    http.change("add_item", {"id": "T4", "kind": "task", "title": "b"})
    link = {"id": "T3", "relation": "related", "target": "T4"}
    first = resend(http, "link", {"action": "link", "data": link})
    assert first.status_code == 200
    again = resend(http, "link", {"action": "link", "data": link | {"position": None}})
    assert (again.status_code, again.json()) == (200, first.json())


def test_a_patch_item_resent_with_its_own_keys_swapped_replays_over_rest(http: Http) -> None:
    http.change("add_item", {"id": "T5", "kind": "task", "title": "a"})
    patch = {"id": "T5", "title": "b", "body": "c"}
    first = resend(http, "patch-own", {"action": "patch_item", "data": patch})
    assert first.status_code == 200
    swapped = {"body": "c", "title": "b", "id": "T5"}
    again = resend(http, "patch-own", {"action": "patch_item", "data": swapped})
    assert (again.status_code, again.json()) == (200, first.json())


def test_a_patch_item_resent_with_its_custom_reordered_is_409_over_rest(http: Http) -> None:
    http.change("add_item", {"id": "T6", "kind": "task", "title": "a"})
    patch = {"id": "T6", "custom": {"a": 1, "b": 2}}
    assert resend(http, "patch-free", {"action": "patch_item", "data": patch}).status_code == 200
    swapped = {"id": "T6", "custom": {"b": 2, "a": 1}}
    refused = resend(http, "patch-free", {"action": "patch_item", "data": swapped})
    assert refused.status_code == 409


def test_a_replace_with_a_nested_null_default_given_against_left_out_is_409(http: Http) -> None:
    """The null rule is for a typed command's own fields only: an item's ``form`` inside
    ``replace``'s content, sent as null and then left out, is other input
    (https://github.com/Richard-Lynch/review-sessions/issues/37)."""
    http.action("revise")
    http.change("add_item", {"id": "T7", "kind": "task", "title": "x"})
    content = ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["content"]
    content["cards"][0]["body"] = "Changed for the nested null."
    assert content["items"][0]["form"] is None
    first = resend(http, "nested-null", {"action": "replace", "data": content})
    assert first.status_code == 200
    del content["items"][0]["form"]
    refused = resend(http, "nested-null", {"action": "replace", "data": content})
    assert refused.status_code == 409


def test_a_typed_field_given_empty_against_left_out_is_409(http: Http) -> None:
    """A typed command keeps only the fields sent: ``"cards": []`` and no ``cards`` differ."""
    http.action("revise")
    content = ok(http.client.get(f"{API}/{http.sid}", headers=ADA)).json()["content"]
    content["cards"] = []
    first = resend(http, "empty-cards", {"action": "replace", "data": content})
    assert first.status_code == 200
    del content["cards"]
    refused = resend(http, "empty-cards", {"action": "replace", "data": content})
    assert refused.status_code == 409
