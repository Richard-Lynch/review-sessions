"""Pydantic schemas: the single source of truth for every boundary (REST, MCP, CLI).

The placeholder ``echo`` tool shows the shape; replace it with the module's real tools.
"""

from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

DEFAULT_TEXT = "hello"

Text = Annotated[str, Field(min_length=1, max_length=100, description="What to echo back.")]


class EchoRequest(BaseModel):
    """What to echo. Every field is optional."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: Text = DEFAULT_TEXT


class Echo(BaseModel):
    """The text, stamped with when it was received (UTC)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    received_at: AwareDatetime
