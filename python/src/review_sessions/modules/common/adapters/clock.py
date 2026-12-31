# Seeded by template-core: yours.
"""The real clock behind ``Clock`` (``common.ports.outbound``)."""

from datetime import UTC, datetime


class SystemClock:
    """Implements ``Clock`` with the system clock, in UTC."""

    def now(self) -> datetime:
        """The current UTC time."""
        return datetime.now(UTC)
