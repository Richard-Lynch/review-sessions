"""Wires the module: its service, the driven adapters it needs, and its interfaces over it."""

from review_sessions.module import Module
from review_sessions.modules.review.adapters.mcp import (
    build_mcp_server,
)
from review_sessions.modules.review.adapters.rest import (
    build_router,
)
from review_sessions.modules.review.adapters.skills import (
    PackagedSkills,
    packaged_skills,
)
from review_sessions.modules.review.application.service import (
    ReviewService,
)

NAME = "review"
DESCRIPTION = "Bundled review skills, served by native MCP discovery and fallback tools"


def build_module(store: PackagedSkills | None = None) -> Module:
    """Build the module over the packaged skills (``registry.py`` calls this)."""
    store = store if store is not None else packaged_skills()
    service = ReviewService(store=store)
    return Module(
        name=NAME,
        description=DESCRIPTION,
        router=build_router(service),
        mcp=build_mcp_server(service, store.provider),
    )
