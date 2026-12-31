"""What leaves the machine: nothing with export off, by any way Logfire has to send.

managed by template-core. A server on this machine stands in for Logfire and an OTLP collector:
no test here sends anywhere else, whatever the environment has.
"""

import json
import os
import subprocess
import sys
import traceback
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from threading import enumerate as threads

import logfire
import pytest
import structlog
from opentelemetry.logs import get_logger
from pydantic import TypeAdapter, ValidationError

from review_sessions import observability

VARIABLE = "REVIEW_SESSIONS_EXPORT_TELEMETRY"
PROJECT = {"project_name": "p", "project_url": "http://127.0.0.1"}
TRACES, METRICS, LOGS = "/v1/traces", "/v1/metrics", "/v1/logs"
EVERYTHING = {TRACES, METRICS, LOGS}
TOKEN = {"LOGFIRE_TOKEN": "made-up"}
DEADLINE_S = 60.0  # for what should take a second: a stall fails instead of hanging the run
OTLP = "OTEL_EXPORTER_OTLP"
# Each way to send: its variables ({url}: the server, {home}: a saved credentials file's directory)
# and what arrives.
WAYS = {
    "token": (TOKEN, EVERYTHING),
    "API key": ({"LOGFIRE_API_KEY": "made-up"}, EVERYTHING),
    "credentials file": ({"LOGFIRE_CREDENTIALS_DIR": "{home}"}, EVERYTHING),
    "Logfire's mode": (TOKEN | {"LOGFIRE_SEND_TO_LOGFIRE": "true"}, EVERYTHING),
    "OTLP": ({f"{OTLP}_ENDPOINT": "{url}"}, EVERYTHING),
    "OTLP traces": ({f"{OTLP}_TRACES_ENDPOINT": "{url}/v1/traces"}, {TRACES}),
    "OTLP metrics": ({f"{OTLP}_METRICS_ENDPOINT": "{url}/v1/metrics"}, {METRICS}),
    "OTLP logs": ({f"{OTLP}_LOGS_ENDPOINT": "{url}/v1/logs"}, {LOGS}),
    "exporter selection": (
        {
            f"{OTLP}_ENDPOINT": "{url}",
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "otlp",
        },
        EVERYTHING,
    ),
}


class Receiver(ThreadingHTTPServer):
    """Answers as Logfire does, and keeps the path of every request."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.received: set[str] = set()


class Answer(BaseHTTPRequestHandler):
    def answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        assert isinstance(self.server, Receiver)
        self.server.received.add(self.path)
        body = json.dumps(PROJECT).encode() if self.path == "/v1/info" else b""
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ruff: ignore[mixed-case-variable-in-class-scope] the names http.server calls
    do_GET = do_POST = answer

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    with Receiver() as server:
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def way(
    receiver: Receiver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], set[str]]]:
    """Set the variables of one way to send, as outside a test; it returns what should arrive."""
    credentials = PROJECT | {"token": "made-up", "logfire_api_url": receiver.url}
    (tmp_path / "logfire_credentials.json").write_text(json.dumps(credentials))
    # ruff: ignore[banned-api] whatever this machine has set must not decide the test
    set_here = [
        name
        for name in os.environ
        if name.upper().startswith(("LOGFIRE_", "OTEL_"))
        or name.upper().endswith("_PROXY")
        or name.upper() == VARIABLE
    ]
    for name in {*set_here, *observability.LOCAL_ONLY, "PYTEST_VERSION"}:
        monkeypatch.setenv(name, "")  # so that undo() also removes what the app sets
        monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", "*")  # the system's proxy settings too
    monkeypatch.setenv("LOGFIRE_BASE_URL", receiver.url)
    monkeypatch.setenv("LOGFIRE_CREDENTIALS_DIR", str(tmp_path / "none"))

    def choose(name: str) -> set[str]:
        variables, arrives = WAYS[name]
        for variable, value in variables.items():
            monkeypatch.setenv(variable, value.format(url=receiver.url, home=tmp_path))
        return arrives

    yield choose
    # Logfire's check of a token still asks the server, which stops next.
    checks = [thread for thread in threads() if thread.name == "check_logfire_token"]
    for check in checks:
        check.join(DEADLINE_S)
    stalled = [check for check in checks if check.is_alive()]
    try:
        monkeypatch.setenv(VARIABLE, "false")
        observability.configure(service="test")  # before the environment is this machine's again
    finally:
        monkeypatch.undo()
        structlog.reset_defaults()
    assert not stalled


def emit() -> None:
    """A span, a log line, a metric and an OpenTelemetry log record, sent if anything sends."""
    with logfire.span("work") as span:
        assert span.is_recording()
        structlog.get_logger().info("checked")
    logfire.metric_counter("checks").add(1)
    get_logger("checks").emit(body="checked")
    assert logfire.force_flush()


def test_a_test_run_never_sends(pytestconfig: pytest.Config) -> None:
    """What python/conftest.py sets up. template-core's own tests prove it with a whole run."""
    # What a library or a new process would read; these alone, since a failure prints them.
    # ruff: ignore[banned-api] set for them, not read by the app
    here = {name: os.environ.get(name) for name in observability.LOCAL_ONLY}
    assert here == observability.LOCAL_ONLY
    assert not observability.may_export()
    assert pytestconfig.getoption("--no-logfire")


@pytest.mark.parametrize("name", WAYS)
def test_each_way_to_send_works(
    name: str, way: Callable[[str], set[str]], receiver: Receiver
) -> None:
    """The default, and the proof that the tests below would see it."""
    arrives = way(name)
    observability.configure(service="test")
    emit()
    assert receiver.received - {"/v1/info"} == arrives


@pytest.mark.parametrize("name", WAYS)
def test_with_export_off_nothing_is_sent_and_the_rest_works(
    name: str,
    way: Callable[[str], set[str]],
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    way(name)
    monkeypatch.setenv(VARIABLE, "false")
    monkeypatch.setenv("LOGFIRE_FLEET", "true")  # Logfire warns, so fails this, if it is still on
    observability.configure(service="test", json=True)
    emit()
    logfire.configure(console=False)  # the project's own call follows
    emit()
    assert receiver.received == set()
    printed = capsys.readouterr()
    assert [json.loads(line)["event"] for line in printed.out.splitlines()] == ["checked"] * 2
    assert not printed.err


@pytest.mark.parametrize(
    ("variable", "in_code", "sent"),
    [(None, False, False), ("true", False, True), ("false", True, False)],
)
def test_the_code_decides_and_the_variable_wins(
    variable: str | None,
    way: Callable[[str], set[str]],
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    *,
    in_code: bool,
    sent: bool,
) -> None:
    way("token")
    if variable is not None:
        monkeypatch.setenv(VARIABLE, variable)
    observability.configure(service="test", export_telemetry=in_code)
    emit()
    assert bool(receiver.received) is sent


SPELLINGS = ["true", "1", "yes", "y", "on", "t", "false", "0", "no", "n", "off", "f"]


@pytest.mark.parametrize("name", [VARIABLE, VARIABLE.lower()])
@pytest.mark.parametrize("spelling", [*SPELLINGS, "True", "OFF"])
@pytest.mark.usefixtures("way")
def test_the_variable_is_read_as_the_other_settings_are(
    name: str, spelling: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, spelling)
    assert observability.may_export() is TypeAdapter(bool).validate_python(spelling)


@pytest.mark.parametrize("typo", ["made-up-value", "2", "null", " true", ""])
def test_a_typo_stops_the_start_and_is_not_shown(
    typo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(bool).validate_python(typo)
    monkeypatch.setenv(VARIABLE, typo)
    with pytest.raises(ValueError, match=f"{VARIABLE} must be one of true, 1, ") as error:
        observability.configure(service="test")
    assert "made-up-value" not in "".join(traceback.format_exception(error.value))


# The package's own __init__.py is the project's, and may import what it likes.
IMPORTS = """
import sys, review_sessions
before = "pydantic_settings" in sys.modules
import review_sessions.observability
assert ("pydantic_settings" in sys.modules) is before
"""


def test_the_switch_adds_no_import() -> None:
    """pydantic-settings would start Logfire's pydantic plugin, whose own settings can fail."""
    # ruff: ignore[subprocess-without-shell-equals-true] this interpreter, on the script above
    subprocess.run([sys.executable, "-c", IMPORTS], check=True, timeout=DEADLINE_S)


# A new process that never calls observability.configure(), as a command and the worker don't.
OWN_CALL = """
import review_sessions.module, logfire
logfire.configure(console=False)
logfire.info("checked")
logfire.force_flush()
"""


def test_the_variable_holds_without_configure(
    way: Callable[[str], set[str]], receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    way("token")
    way("OTLP")
    script = [sys.executable, "-c", OWN_CALL]
    for value, sent in (("true", True), ("false", False)):
        monkeypatch.setenv(VARIABLE, value)
        receiver.received.clear()
        # ruff: ignore[subprocess-without-shell-equals-true] this interpreter, on the script above
        subprocess.run(script, check=True, timeout=DEADLINE_S)
        assert bool(receiver.received) is sent
