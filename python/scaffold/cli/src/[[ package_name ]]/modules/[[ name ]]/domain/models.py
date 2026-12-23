"""Pydantic schemas the use cases return, and the commands print as JSON.

The placeholder ``run`` command shows the shape; replace it with the module's real commands.
"""

from pydantic import AwareDatetime, BaseModel, ConfigDict


class RunReport(BaseModel):
    """What a run did: whether it only said what it would do, and when (UTC)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dry_run: bool
    ran_at: AwareDatetime
