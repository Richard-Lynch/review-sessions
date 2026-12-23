"""Driving port: the use cases the interfaces call. Async, so an implementation can await I/O."""

from typing import Protocol

from review_sessions.modules.review.domain.models import (
    SkillCatalog,
    SkillFileContent,
)


class ReviewUseCases(Protocol):
    """What the outside world can ask of this module. Every call is read-only."""

    async def list_skills(self) -> SkillCatalog:
        """Every bundled skill and its files."""
        ...

    async def read_skill(self, name: str, path: str) -> SkillFileContent:
        """One file of one skill. Raises ``UnknownSkillError`` for an unknown name or path."""
        ...
