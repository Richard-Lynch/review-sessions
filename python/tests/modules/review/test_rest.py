"""REST interface for the skills: the listing, exact reads, refusals and the OpenAPI paths."""

from typing import NoReturn

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.rest import LIST_SKILLS
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT, PackagedSkills
from review_sessions.modules.review.application.service import UNKNOWN
from tests.conftest import app_settings, generic_failure

SKILLS = "/api/review/v1/skills"


def test_lists_skills(client: TestClient) -> None:
    reply = client.get(SKILLS)
    assert reply.status_code == 200
    names = [skill["name"] for skill in reply.json()["skills"]]
    assert names == ["review-close", "review-iterate", "review-start"]


def test_reads_a_nested_file_exactly(client: TestClient) -> None:
    reply = client.get(f"{SKILLS}/review-close/references/handoff.md")
    assert reply.status_code == 200
    body = reply.json()
    raw = (SKILLS_ROOT / "review-close" / "references" / "handoff.md").read_bytes()
    assert body["text"].encode() == raw
    assert (body["path"], body["media_type"]) == ("references/handoff.md", "text/markdown")


@pytest.mark.parametrize(
    "path",
    [
        "review-start/missing.md",
        "unknown/SKILL.md",
        "review-start/%2E%2E/review-close/SKILL.md",
        "review-start/..%2F..%2Fpyproject.toml",
    ],
)
def test_unknown_or_traversal_is_404_without_host_paths(client: TestClient, path: str) -> None:
    reply = client.get(f"{SKILLS}/{path}")
    assert reply.status_code in {404, 422}
    assert str(SKILLS_ROOT) not in reply.text
    if reply.status_code == 404:
        assert reply.json()["detail"] == UNKNOWN
        assert set(reply.json()) == {"detail", "recovery"}
        assert reply.json()["recovery"] == LIST_SKILLS  # the route a REST client can call


def test_invalid_name_is_422(client: TestClient) -> None:
    assert client.get(f"{SKILLS}/Not_A_Name/SKILL.md").status_code == 422


def test_openapi_lists_both_routes(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) >= {SKILLS, f"{SKILLS}/{{name}}/{{path}}"}
    assert all(set(paths[p]) == {"get"} for p in (SKILLS, f"{SKILLS}/{{name}}/{{path}}"))


PRIVATE_PATH = "/srv/private/skills/review-start"


async def store_down() -> NoReturn:
    raise PermissionError(PRIVATE_PATH)


def test_a_storage_failure_never_reaches_review_rest_clients(
    module: Module, store: PackagedSkills, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "bundles", store_down)
    app = create_app(app_settings(), modules=(module,))
    with TestClient(app, raise_server_exceptions=False) as raw, capture_logs() as logged:
        reply = raw.get("/api/review/v1/skills")
    assert reply.status_code == 500
    error_id = generic_failure(**reply.json())
    assert PRIVATE_PATH not in reply.text
    (entry,) = [e for e in logged if e.get("error_id") == error_id]
    assert entry["error_type"] == "builtins.PermissionError"
    assert PRIVATE_PATH not in str(logged)


def test_every_review_route_documents_the_generic_500(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    operations = [
        op for name, ops in paths.items() if name.startswith("/api/") for op in ops.values()
    ]
    assert len(operations) == 2  # the catalog and one file
    for operation in operations:
        assert operation["responses"]["500"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ProblemBody"
        }
