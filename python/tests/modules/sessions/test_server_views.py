"""Views the server builds, written for the web client's schema tests to parse.

The museum fixture goes through the REST interface exactly as a client drives it: created,
a reviewer granted, published, answered, revised and published again. The views read back
(the session as its owner and as its reviewer, readiness, impacts, a history page and a
feedback page) are compared with the committed file the web tests parse, so a server change
that alters a view fails here until the file is regenerated:

    make python-test ARGS="tests/modules/sessions/test_server_views.py --regenerate-server-views"
    make web-fix  # the file is the web tree's, so Prettier lays it out; values are compared

IDs and timestamps are made deterministic (a counting UUID source and the fixed clock), so the
file changes only when a view does.
"""

import json
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from review_sessions.modules.sessions.domain import models
from tests.modules.sessions.conftest import REVIEWER
from tests.modules.sessions.test_rest import ADA, API, CLEO, ok

GOLDEN = Path(__file__).parent / "fixtures/museum_package.json"
VIEWS = Path(__file__).parents[4] / "web/src/modules/sessions/test/server-views.json"
REGENERATE = "--regenerate-server-views"


@pytest.fixture
def counted_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    numbers = iter(range(1, 1_000_000))
    monkeypatch.setattr(models, "uuid4", lambda: UUID(int=next(numbers)))


class Driver:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.sid = ""
        self.version = 0
        self.keys = 0

    def key(self) -> str:
        self.keys += 1
        return f"views-{self.keys}"

    def track(self, body: dict[str, object]) -> None:
        sid, version = body["id"], body["version"]
        assert isinstance(sid, str)
        assert isinstance(version, int)
        self.sid, self.version = sid, version

    def post(self, path: str, body: dict[str, object], who: dict[str, str] = ADA) -> None:
        sent = {"version": self.version, "retry_key": self.key(), **body}
        self.track(ok(self.client.post(f"{API}/{self.sid}{path}", json=sent, headers=who)).json())

    def get(self, path: str, who: dict[str, str] = ADA, **params: str) -> object:
        return ok(self.client.get(f"{API}/{self.sid}{path}", params=params, headers=who)).json()


def build(client: TestClient) -> dict[str, object]:
    package = json.loads(GOLDEN.read_text())
    driver = Driver(client)
    imported = client.post(
        f"{API}/import", json={"package": package, "retry_key": "views-0"}, headers=ADA
    )
    driver.track(ok(imported).json())
    view = driver.get("")
    assert isinstance(view, dict)
    content = view["content"]
    assert isinstance(content, dict)
    items = content["items"]
    assert isinstance(items, list)
    first = items[0]
    assert isinstance(first, dict)
    item = str(first["id"])
    driver.post("/member", {"data": {"id": REVIEWER.id, "role": "reviewer"}})
    revision = driver.get("/readiness")
    assert isinstance(revision, dict)
    number = revision["revision"]
    answer: dict[str, object] = {"revision": number, "item_id": item, "choice": "accept"}
    driver.post("/feedback", answer | {"comment": "Clear."}, CLEO)
    driver.post("/revise", {"data": {}})
    patch = {"action": "patch_item", "data": {"id": item, "title": "A clearer title"}}
    driver.post("/change", {"command": patch})
    driver.post("/publish", {"data": {}})
    return {
        "session": driver.get(""),
        "session_reviewer": driver.get("", CLEO),
        "readiness": driver.get("/readiness"),
        "impacts": driver.get("/impacts"),
        "history": driver.get("/history"),
        "feedback": driver.get("/feedback", CLEO),
    }


@pytest.mark.usefixtures("counted_ids")
def test_the_committed_server_views_are_what_the_server_builds(
    client: TestClient, request: pytest.FixtureRequest
) -> None:
    built = json.loads(json.dumps(build(client)))  # as JSON, the way the web tests read it
    if request.config.getoption(REGENERATE):
        VIEWS.write_text(json.dumps(built, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(VIEWS.read_text(encoding="utf-8")) == built, (
        f"{VIEWS.name} is stale: run this test with {REGENERATE}, then make web-fix, and commit"
    )
