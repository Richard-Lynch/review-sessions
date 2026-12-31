"""What a module hands the composition root: its interfaces over one use-case port (D64).

managed by template-core.
"""

import re
from dataclasses import dataclass

from fastapi import APIRouter
from fastmcp import FastMCP
from fastmcp import settings as mcp_settings

# First of the package's imports: it makes structlog's defaults safe before project code can log.
from review_sessions import observability  # ruff: ignore[unused-import] imported for that

# An unexpected error's text can hold a query, a path or a record: MCP clients never get it. It is
# the default of every server made from here on; a server's own argument or the variable wins.
if "mask_error_details" not in mcp_settings.model_fields_set:  # FASTMCP_MASK_ERROR_DETAILS
    mcp_settings.mask_error_details = True

NAME = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


@dataclass(frozen=True)
class Module:
    """One group of related capabilities, served over each of the app's interfaces.

    ``main.py`` serves ``router`` under ``/api/<name>``.
    ``main.py`` mounts ``mcp`` under the namespace ``<name>``: a tool ``t`` is ``<name>_t``.
    Each route and its tool share a function name (``tests/test_app.py`` checks the pairing).
    """

    name: str
    """snake_case: the URL segment, the MCP tool prefix and the command group."""
    description: str
    """One sentence for clients: what this module is for."""
    router: APIRouter
    mcp: FastMCP

    def __post_init__(self) -> None:
        """Reject a name that is not valid everywhere it is used."""
        if NAME.fullmatch(self.name) is None:
            msg = f"module name {self.name!r} must be snake_case: {NAME.pattern}"
            raise ValueError(msg)
