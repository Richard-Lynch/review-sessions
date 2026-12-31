# Seeded by template-core: yours.
"""Driven ports every module may depend on: what the domain asks the outside world for."""

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Where a service gets the current time: it asks instead of reading it, so tests control it."""

    def now(self) -> datetime:
        """The current time, timezone-aware."""
        ...
