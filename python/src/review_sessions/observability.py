"""Logging + tracing setup. Call configure() once, in the entrypoint.

managed by template-core.
"""

import logging
import sys

import logfire
import structlog
from structlog.typing import Processor


def configure(*, service: str, level: str = "INFO", json: bool | None = None) -> None:
    """Configure structlog + Logfire identically in every service (D19).

    Args:
        service: Service name reported in traces.
        level: Minimum log level name, e.g. ``"INFO"``.
        json: Force JSON output; defaults to JSON when stderr is not a TTY.
    """
    json = (not sys.stderr.isatty()) if json is None else json
    logfire.configure(service_name=service, send_to_logfire="if-token-present", console=False)
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.dict_tracebacks if json else structlog.dev.set_exc_info,
        logfire.StructlogProcessor(),  # must come before the renderer
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer(),
    ]
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        cache_logger_on_first_use=True,
    )
