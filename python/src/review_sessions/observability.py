"""Logging + tracing setup. Call configure() once, in the entrypoint.

managed by template-core.
"""

import importlib.util
import logging
import os
import sys

import logfire
import structlog
from structlog import dev
from structlog.typing import Processor

# Logfire's own switches for each way it sends. In the environment, because nothing else turns off
# its OTLP exporters, and so that child processes and the project's own logfire.configure() obey.
LOCAL_ONLY = {
    "LOGFIRE_SEND_TO_LOGFIRE": "false",
    "LOGFIRE_FLEET": "false",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}
VARIABLE = "REVIEW_SESSIONS_EXPORT_TELEMETRY"
# What the app's other settings accept, in any case. Read here without pydantic-settings: importing
# that also starts Logfire's pydantic plugin, with settings and errors of its own.
SPELLINGS = dict.fromkeys(("true", "1", "yes", "y", "on", "t"), True) | dict.fromkeys(
    ("false", "0", "no", "n", "off", "f"), False
)


def may_export(*, in_code: bool = True) -> bool:
    """Whether telemetry may leave this machine; if not, turn off every way Logfire has to send it.

    The variable wins over ``in_code``. The switch is read when the process starts and configures;
    changing it in a running process isn't supported.

    Raises:
        ValueError: the variable is neither true nor false. It doesn't show the value.
    """
    # ruff: ignore[banned-api] read here for the reason above; its name in any case, as in Settings
    value = {name.lower(): value for name, value in os.environ.items()}.get(VARIABLE.lower())
    export = in_code if value is None else SPELLINGS.get(value.lower())
    if export is None:
        msg = f"{VARIABLE} must be one of {', '.join(SPELLINGS)}, or unset"
        raise ValueError(msg)
    if not export:
        os.environ.update(LOCAL_ONLY)  # ruff: ignore[banned-api] written for logfire, not read
    return export


may_export()  # on import, before project code: a command and the worker never call configure()

# An error's local variables can hold tokens and personal data: no log prints them.
TRACEBACKS = structlog.processors.ExceptionRenderer(
    structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
)


def console_like(default: dev.ConsoleRenderer) -> dev.ConsoleRenderer:
    """A console renderer in ``default``'s colours, whose errors have no local variables."""
    formatter = dev.plain_traceback
    if importlib.util.find_spec("rich") is not None:
        color_system = "truecolor" if default.colors else None
        formatter = dev.RichTracebackFormatter(show_locals=False, color_system=color_system)
    return dev.ConsoleRenderer(colors=default.colors, exception_formatter=formatter)


# For a command and the worker, which never call configure(): structlog's defaults, made safe.
if not structlog.is_configured():  # never the project's own configuration
    defaults = structlog.get_config()["processors"]
    structlog.configure(
        processors=[console_like(p) if isinstance(p, dev.ConsoleRenderer) else p for p in defaults]
    )


def configure(
    *,
    service: str,
    level: str = "INFO",
    json: bool | None = None,
    export_telemetry: bool = True,
) -> None:
    """Configure structlog + Logfire identically in every service (D19).

    Args:
        service: Service name reported in traces.
        level: Minimum log level name, e.g. ``"INFO"``.
        json: Force JSON output; defaults to JSON when stderr is not a TTY.
        export_telemetry: ``False`` keeps traces, metrics and logs on this machine. ``True`` sends
            them where the environment says, if it does (docs/template/python.md).
            ``REVIEW_SESSIONS_EXPORT_TELEMETRY`` wins over it.
    """
    json = (not sys.stderr.isatty()) if json is None else json
    send = "if-token-present" if may_export(in_code=export_telemetry) else False
    logfire.configure(service_name=service, send_to_logfire=send, console=False)
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        TRACEBACKS if json else dev.set_exc_info,
        logfire.StructlogProcessor(),  # must come before the renderer
        structlog.processors.JSONRenderer() if json else console_like(dev.ConsoleRenderer()),
    ]
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        cache_logger_on_first_use=True,
    )
