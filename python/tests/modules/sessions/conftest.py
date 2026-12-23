"""A fictional museum review: its people, its tokens, and the module wired over a memory store."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.sessions.adapters.auth import TokenActors
from review_sessions.modules.sessions.application.service import Service
from review_sessions.modules.sessions.domain.models import Actor, Content
from review_sessions.modules.sessions.module import build_module
from tests.conftest import TOKENS, FixedClock, app_settings, authorization
from tests.modules.sessions.fakes import MemorySessions

OWNER = Actor(id="ada.owner", kind="human")
REVIEWER = Actor(id="cleo.reviewer", kind="human")
READER = Actor(id="dev.reader", kind="human")
AGENT = Actor(id="drafting-agent", kind="agent")
OUTSIDER = Actor(id="eve.outsider", kind="human")
EDITOR = Actor(id="finn.editor", kind="human")  # a human editor: drafts, but never decides
TOKEN = {actor.id: token for token, actor in TOKENS.items()}


PEOPLE = TokenActors(
    {token: Actor(id=actor.id, kind=actor.kind) for token, actor in TOKENS.items()}
)


def bearer(actor: Actor) -> dict[str, str]:
    return {"Authorization": authorization(TOKEN[actor.id])}


def guide() -> Content:
    """Two questions, a section and a reference: the worked example's first round."""
    return Content.model_validate(
        {
            "title": "East wing audio guide",
            "cards": [
                {
                    "id": "Q1",
                    "kind": "question",
                    "title": "Opening hours",
                    "body": "Open 10 to 4, café 🎧 included.",
                    "recommendation": "Keep the current hours.",
                },
                {
                    "id": "Q2",
                    "kind": "question",
                    "title": "Step-free route",
                    "body": "Use the stairs, then the stairs again.",
                    "evidence": ["R1"],
                },
                {"id": "S1", "kind": "section", "title": "Background", "body": "Layout notes."},
            ],
            "references": [
                {"id": "R1", "title": "Access map", "version": "1", "locator": "maps/access.md"},
                {"id": "R2", "title": "Style guide", "version": "1", "locator": "style.md"},
            ],
        }
    )


@pytest.fixture
def repo() -> MemorySessions:
    return MemorySessions()


@pytest.fixture
def service(repo: MemorySessions) -> Service:
    return Service(repo=repo, clock=FixedClock(), people=PEOPLE)


@pytest.fixture
def module(service: Service) -> Module:
    return build_module(app_settings().token_actors(), service)


@pytest.fixture
def client(module: Module) -> Iterator[TestClient]:
    """HTTP client against the app serving only this module, with its lifespan running."""
    with TestClient(create_app(app_settings(), modules=(module,))) as api:
        yield api
