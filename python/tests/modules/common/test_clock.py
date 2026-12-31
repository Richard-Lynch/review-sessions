# Seeded by template-core: yours.
"""The real clock, under time-machine: frozen and travelling time without sleeping."""

from datetime import UTC, datetime, timedelta

import time_machine

from review_sessions.modules.common.adapters.clock import SystemClock
from review_sessions.modules.common.ports.outbound import Clock
from tests.conftest import NOW


def test_system_clock_reads_the_current_utc_time() -> None:
    clock: Clock = SystemClock()  # it implements the port
    with time_machine.travel(NOW, tick=False):
        assert clock.now() == NOW


def test_time_moves_on_between_calls() -> None:
    clock = SystemClock()
    with time_machine.travel(NOW, tick=False) as traveller:
        traveller.shift(timedelta(hours=1))
        assert clock.now() == datetime(2026, 1, 2, 4, 4, 5, tzinfo=UTC)
