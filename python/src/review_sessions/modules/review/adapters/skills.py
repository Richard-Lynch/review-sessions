"""The packaged skill folders, read once: one manifest for native discovery and the fallback tools.

``SkillsDirectoryProvider`` scans ``review_sessions/skills/`` at construction (an invalid folder
fails startup). The MCP server registers it, so a client with the Skills extension
(``Client(extensions=[SkillsClientExtension()])``) lists and reads the skills natively; the
``PackagedSkills`` store below hands the very same ``Skill`` objects to the fallback tools.
"""

from collections.abc import Iterable, Mapping
from pathlib import Path

from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillsDirectoryProvider

import review_sessions
from review_sessions.modules.review.domain.models import (
    SkillBundle,
    SkillFileInfo,
    SkillSummary,
)

SKILLS_ROOT = Path(review_sessions.__file__).parent / "skills"


def _description(skill: Skill) -> str:
    value = skill.frontmatter.root.get("description")
    return value if isinstance(value, str) else ""


def bundle(skill: Skill) -> SkillBundle:
    """A skill as the service sees it: its manifest entry and its files' bytes."""
    files = [
        SkillFileInfo(path=file_path, digest=file.digest, size=file.size)
        for file_path, file in sorted(skill.manifest.files.items())
    ]
    return SkillBundle(
        summary=SkillSummary(name=skill.name, description=_description(skill), files=files),
        contents=dict(skill.files),
    )


def skill_pairs(catalog: object) -> list[tuple[str, Skill]]:
    """A provider's catalog (a mapping by path, or skills) as ``(path, skill)`` pairs."""
    if isinstance(catalog, Mapping):
        return [(str(path), skill) for path, skill in catalog.items() if isinstance(skill, Skill)]
    if isinstance(catalog, Iterable):
        return [(skill.name, skill) for skill in catalog if isinstance(skill, Skill)]
    return []


class PackagedSkills:
    """Implements ``SkillStore`` over a ``SkillsDirectoryProvider``'s own catalog."""

    def __init__(self, provider: SkillsDirectoryProvider) -> None:
        self.provider = provider

    async def bundles(self) -> dict[str, SkillBundle]:
        """Every skill the provider serves, keyed by name."""
        pairs = skill_pairs(await self.provider.load_skills())
        return {skill.name: bundle(skill) for _, skill in pairs}


def packaged_skills(root: Path = SKILLS_ROOT) -> PackagedSkills:
    """The store over the skills shipped inside the installed package."""
    return PackagedSkills(SkillsDirectoryProvider(root))
