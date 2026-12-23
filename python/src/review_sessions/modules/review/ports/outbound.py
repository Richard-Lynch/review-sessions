"""Driven ports: what this module needs from the outside world, implemented in ``adapters/``.

``SkillStore`` is the one manifest both delivery paths share: ``adapters/skills.py`` reads the
packaged skill folders once, and the native Skills extension and the fallback tools serve it.
"""

from typing import Protocol

from review_sessions.modules.review.domain.models import (
    SkillBundle,
)


class SkillStore(Protocol):
    """Where the bundled skills come from."""

    async def bundles(self) -> dict[str, SkillBundle]:
        """Every skill, keyed by name."""
        ...
