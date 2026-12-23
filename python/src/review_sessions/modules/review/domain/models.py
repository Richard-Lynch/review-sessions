"""Pydantic schemas for the bundled review skills: the single source of truth for every boundary.

A skill is a folder of text files (``SKILL.md`` plus references and examples). Clients reach the
same bytes two ways: the MCP Skills extension (``skill://<name>/<path>`` resources) or the
fallback ``list_skills`` / ``read_skill`` tools and routes, which this module's models describe.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

SkillName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
        description="A bundled skill's name, such as review-start.",
    ),
]
SkillPath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=255,
        description="A file's path inside its skill, such as SKILL.md or references/handoff.md.",
    ),
]


class Frozen(BaseModel):
    """Immutable, strict boundary model."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SkillFileInfo(Frozen):
    """One file of a skill, described without its content."""

    path: str
    digest: str = Field(description="The file's digest, as the Skills extension reports it.")
    size: int = Field(ge=0, description="The file's size in bytes.")


class SkillSummary(Frozen):
    """One bundled skill: what it is for and every file it holds."""

    name: str
    description: str
    files: list[SkillFileInfo]


class SkillCatalog(Frozen):
    """Every bundled skill, ordered by name."""

    skills: list[SkillSummary]


class SkillFileContent(Frozen):
    """One file's exact content: UTF-8 text, with the digest and size of its bytes."""

    name: str
    path: str
    digest: str
    size: int
    media_type: str
    text: str


class SkillBundle(Frozen):
    """What the skill store hands the service: a skill's manifest and its files' bytes."""

    summary: SkillSummary
    contents: dict[str, bytes]


class UnknownSkillError(Exception):
    """No such skill or file in the manifest. Not a LookupError: a KeyError is a fault."""
