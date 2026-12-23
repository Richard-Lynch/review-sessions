"""Test doubles for the module's ports."""

from review_sessions.modules.review.domain.models import (
    SkillBundle,
    SkillFileInfo,
    SkillSummary,
)

SKILL = SkillBundle(
    summary=SkillSummary(
        name="museum-tour",
        description="A fictional skill.",
        files=[SkillFileInfo(path="SKILL.md", digest="sha256:00", size=5)],
    ),
    contents={"SKILL.md": b"Hall\n"},
)


class OneSkill:
    """A ``SkillStore`` double holding one fictional skill."""

    async def bundles(self) -> dict[str, SkillBundle]:
        return {SKILL.summary.name: SKILL}
