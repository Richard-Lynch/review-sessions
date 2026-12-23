"""The module over the packaged skills, alone and as the app serves it."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from review_sessions.main import create_app
from review_sessions.module import Module
from review_sessions.modules.review.adapters.skills import (
    PackagedSkills,
    packaged_skills,
)
from review_sessions.modules.review.application.service import (
    ReviewService,
)
from review_sessions.modules.review.module import build_module
from tests.conftest import app_settings


@pytest.fixture(scope="session")
def store() -> PackagedSkills:
    return packaged_skills()


@pytest.fixture
def service(store: PackagedSkills) -> ReviewService:
    return ReviewService(store=store)


@pytest.fixture
def module(store: PackagedSkills) -> Module:
    return build_module(store)


@pytest.fixture
def client(module: Module) -> Iterator[TestClient]:
    """HTTP client against the app serving only this module, with its lifespan running."""
    with TestClient(create_app(app_settings(), modules=(module,))) as test_client:
        yield test_client
