"""MCP interface: mounted under the module's name, so ``list_skills`` is ``review_list_skills``.

Two paths to the same bytes: the native Skills extension (the ``SkillsDirectoryProvider`` added
here; mounted servers' skills are re-served by the parent) and, for clients without it, the
``list_skills`` and ``read_skill`` tools.
"""

from collections.abc import Awaitable

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.skills.provider import SkillsDirectoryProvider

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
from review_sessions.problem import SchemaRefusals, unexpected

# MCP tool annotations (the spec's camelCase keys): a read-only, repeatable, closed-world tool.
_READ_ONLY = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}


async def guarded[T](work: Awaitable[T]) -> T:
    """Await a use case; an unknown skill or file, or an unexpected failure, is a ToolError.

    Raised after the ``except`` block, so it carries no cause or context; an unexpected
    failure is logged sanitised and answered with the generic problem.
    """
    failure: ToolError
    try:
        return await work
    except UnknownSkillError as error:
        failure = ToolError(
            f"{error} Next: call review_list_skills for the names and paths that exist."
        )
    except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] logged sanitised, generic reply
        failure = ToolError(str(unexpected(error, interface="mcp", operation="review")))
    raise failure


def build_mcp_server(use_cases: ReviewUseCases, provider: SkillsDirectoryProvider) -> FastMCP:
    """Create the tools, delegating every call to ``use_cases``, and serve ``provider`` natively."""
    server = FastMCP(name="review", mask_error_details=True)
    server.add_middleware(SchemaRefusals())
    server.add_provider(provider)

    @server.tool(annotations=_READ_ONLY)
    async def list_skills() -> SkillCatalog:
        """List every bundled review skill with each file's path, digest and size.

        Fallback for clients without the MCP Skills extension; read files with read_skill.
        """
        return await guarded(use_cases.list_skills())

    @server.tool(annotations=_READ_ONLY)
    async def read_skill(name: SkillName, path: SkillPath) -> SkillFileContent:
        """Read one file of one skill (for example name=review-start, path=SKILL.md).

        Returns the exact packaged text with its digest. Only paths that list_skills returns exist.
        """
        return await guarded(use_cases.read_skill(name, path))

    return server
