"""Every module the app serves, in the order clients list them. ``make module`` adds new ones.

Seeded by template-core: yours.
"""

from review_sessions.module import Module
from review_sessions.modules.review.module import build_module as build_review
from review_sessions.modules.sessions.module import build_module as build_sessions
from review_sessions.settings import Settings

# module:imports (`make module` adds an import above this line)


def build_modules(settings: Settings) -> tuple[Module, ...]:
    """Build every module with its real adapters."""
    return (
        build_sessions(settings.token_actors()),
        build_review(),
        # module:modules (`make module` adds a call above this line)
    )
