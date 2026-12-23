"""REST interface: ``main.py`` serves these routes under ``/api/<module name>``.

Each route shares its function name with an MCP tool (``tests/test_app.py`` checks the pairing).
Both are read-only: no discovery or read changes anything.
"""

from typing import Annotated

from fastapi import APIRouter, Path

from review_sessions.modules.review.domain.models import (
    SkillCatalog,
    SkillFileContent,
    SkillName,
    SkillPath,
    UnknownSkillError,
)
from review_sessions.modules.review.ports.inbound import (
    ReviewUseCases,
)
from review_sessions.problem import ProblemError, responses

PREFIX = "/v1/skills"
LIST_SKILLS = "List the skills (GET /api/review/v1/skills) for the names and paths that exist."


def build_router(use_cases: ReviewUseCases) -> APIRouter:
    """Create the routes, delegating every call to ``use_cases``."""
    router = APIRouter(prefix=PREFIX)

    @router.get("", responses=responses())
    async def list_skills() -> SkillCatalog:
        """Every bundled review skill with each file's path, digest and size."""
        return await use_cases.list_skills()

    @router.get(
        "/{name}/{path:path}",
        responses=responses(404, 422),
    )
    async def read_skill(
        name: Annotated[SkillName, Path()], path: Annotated[SkillPath, Path()]
    ) -> SkillFileContent:
        """One file of one skill, exactly as packaged: the bytes the Skills extension serves."""
        try:
            return await use_cases.read_skill(name, path)
        except UnknownSkillError as error:
            raise ProblemError(404, str(error), LIST_SKILLS) from error

    return router
