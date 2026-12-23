"""Shared fixtures, test doubles, hypothesis profiles and this project's pytest settings.

Seeded by template-core: yours. pytest's base config is the template's pytest.toml; add markers and
warning filters in ``pytest_configure`` below.
"""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import structlog
from fastapi.testclient import TestClient
from hypothesis import settings

from review_sessions.main import create_app
from review_sessions.problem import INTERNAL_DETAIL, RECOVERY
from review_sessions.settings import Settings, TokenActor

# Profiles: `standard` by default. Pick another on the command line: `make test
# ARGS="--hypothesis-profile=thorough"` (more examples, before a release, say) or `quick` (a fast
# local loop).
# No deadline in any: CI runners are slow and noisy. Tests can't read os.environ (banned), so the
# profile is chosen on the command line, never from an environment variable.
settings.register_profile("standard", max_examples=100, deadline=None)
settings.register_profile("quick", max_examples=10, deadline=None)
settings.register_profile("thorough", max_examples=1000, deadline=None)
settings.load_profile("standard")


def pytest_configure(config: pytest.Config) -> None:
    """This project's markers and warning filters, added to the template's pytest.toml.

    pytest.toml registers `slow` and `integration`. Add a marker with
    ``config.addinivalue_line("markers", "name: what it means")``, and a dependency's warning you
    accept as a "filterwarnings" line naming its module.
    """


NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

# Fictional bearer tokens for fictional people: the tests' only credentials.
TOKENS = {
    "test-token-ada-owner-0001": TokenActor(id="ada.owner", kind="human"),
    "test-token-cleo-reviewer-02": TokenActor(id="cleo.reviewer", kind="human"),
    "test-token-dev-reader-00003": TokenActor(id="dev.reader", kind="human"),
    "test-token-drafting-agent-4": TokenActor(id="drafting-agent", kind="agent"),
    "test-token-eve-outsider-005": TokenActor(id="eve.outsider", kind="human"),
    "test-token-helper-agent-006": TokenActor(id="helper-agent", kind="agent"),
    "test-token-finn-editor-0007": TokenActor(id="finn.editor", kind="human"),
}

SCHEME = "Bearer"


def authorization(token: str, scheme: str = SCHEME) -> str:
    """An Authorization header value, built at runtime so no source line reads as a credential."""
    return f"{scheme} {token}"


TOKENS_ENV = "REVIEW_SESSIONS_ACTOR_TOKENS"
TOKEN_LIST = [{"token": token, **actor.model_dump()} for token, actor in TOKENS.items()]


def app_settings(**overrides: object) -> Settings:
    """Settings with the fictional tokens (tests never read the environment)."""
    values: dict[str, object] = {"cors_origins": (), "actor_tokens": TOKEN_LIST, **overrides}
    return Settings.model_validate(values)


class FixedClock:
    """A ``Clock`` port double (``common.ports.outbound``) that always says ``at``."""

    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


@pytest.fixture(autouse=True)
def fresh_structlog() -> Iterator[None]:
    """Each test starts from structlog's defaults: configure() in one test (a level filter, say)
    would otherwise leak into whichever tests the same xdist worker runs next."""
    yield
    structlog.reset_defaults()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def client() -> Iterator[TestClient]:
    """HTTP client against the fully wired app (every registered module), lifespan running."""
    with TestClient(create_app(app_settings())) as test_client:
        yield test_client


@pytest.fixture(autouse=True, scope="session")
def actor_tokens_env() -> Iterator[None]:
    """Every test runs on the fictional token mapping, from the environment.

    Workaround for https://github.com/Richard-Lynch/template-core/issues/272: the scaffolded
    module fixture (template-owned) builds ``Settings(cors_origins=())`` itself, and this app
    requires its actor-token mapping. The mapping is forced, never a default, so a real token in
    a developer's environment never reaches a test, and the app's rule is unchanged:
    tests/test_app.py proves startup fails without the variable.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(TOKENS_ENV, json.dumps(TOKEN_LIST))
        yield


GENERIC_DETAIL = re.compile(rf"{re.escape(INTERNAL_DETAIL)} Error id: ([0-9a-f]{{16}})\.")
USER_CONTENT = "Private-Content-Marker-7"  # fictional user content that must never be logged


def generic_failure(detail: str, recovery: str | None = None) -> str:
    """Assert the generic 500 problem (REST body or MCP text) and return its error id."""
    if recovery is None:  # MCP: "<detail> Next: <recovery>"
        detail, _, recovery = detail.partition(" Next: ")
    found = GENERIC_DETAIL.fullmatch(detail)
    assert found is not None, detail
    assert recovery == RECOVERY[500]
    return found[1]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--regenerate-server-views",
        action="store_true",
        help="Rewrite the web client's server-views.json from what the server builds.",
    )
