"""Wires the module: its service, the driven adapters it needs, and its interfaces over it."""

from collections.abc import Mapping

from review_sessions.module import Module
from review_sessions.modules.common.adapters.clock import (
    SystemClock,
)
from review_sessions.modules.common.adapters.db import (
    sessions,
)
from review_sessions.modules.sessions.adapters.auth import (
    TokenActors,
)
from review_sessions.modules.sessions.adapters.db import (
    SqlSessions,
)
from review_sessions.modules.sessions.adapters.gateway import (
    Gateway,
)
from review_sessions.modules.sessions.adapters.mcp import (
    build_mcp_server,
)
from review_sessions.modules.sessions.adapters.rest import (
    build_router,
)
from review_sessions.modules.sessions.application.reviews import ReviewService
from review_sessions.modules.sessions.application.service import (
    Service,
)
from review_sessions.modules.sessions.domain.models import Actor
from review_sessions.settings import TokenActor

NAME = "sessions"
DESCRIPTION = "Draft, publish and review versioned sessions"


def build_module(tokens: Mapping[str, TokenActor], use_cases: Service | None = None) -> Module:
    """Build the module over Postgres (``registry.py`` calls this with the settings' tokens).

    ``tokens`` maps each bearer token to its actor; an empty mapping is refused, so the module
    never serves without trusted identities. The same mapping is the service's ``Directory``
    of who is human, so an agent owner can grant roles to configured humans only.
    """
    actors = TokenActors({t: Actor(id=a.id, kind=a.kind) for t, a in tokens.items()})
    use_cases = (
        use_cases
        if use_cases is not None
        else Service(repo=SqlSessions(sessions()), clock=SystemClock(), people=actors)
    )
    gateway = Gateway(use_cases, ReviewService(use_cases), actors)
    return Module(
        name=NAME,
        description=DESCRIPTION,
        router=build_router(gateway),
        mcp=build_mcp_server(gateway),
    )
