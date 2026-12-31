"""Run things in this checkout's devcontainer: the one bridge from the host.

managed by template-core.

    python3 tools/dev.py env               check the dk pin; write .env; recreate a stale container
    python3 tools/dev.py run <command...>  run a command in the devcontainer (started if needed)
    python3 tools/dev.py up                build/start this checkout's devcontainer
    python3 tools/dev.py down              stop and remove its containers (volumes are kept)
    python3 tools/dev.py clean             remove all it made in Docker: containers, volumes, images
    python3 tools/dev.py urls              host URLs of the dev servers' published ports
    python3 tools/dev.py mcp               MCP over stdio to this checkout's app (`.mcp.json`)
    python3 tools/dev.py dk <args...>      devkit-core's `dk` on the host, at the dev image's pin
    python3 tools/dev.py bootstrap [--local] [--public [--publish-email]]
                                           a fresh copy to a green repo on GitHub (L1, resumable)
    python3 tools/dev.py --with-args <any of these>
                                           with the words of $ARGS after it, split as a shell splits
                                           them, run by none: a make target's ARGS

On the host, `make <target>` is `dev.py run make <target>` (make/bridge.mk), so a person, Claude
Code or a git hook runs exactly what CI runs. Inside the devcontainer (IN_DEVCONTAINER=1) `run`
runs the command directly.

Each checkout, git worktrees included, is its own compose project (compose.yaml), named
`<dir>-<hash of its path>` in .env. `env` also writes CONFIG_HASH, a hash of everything the dev
container is built from; the running container carries it as a label, and when it differs (a
template update, an added stack) `env` takes the project down so the next `devcontainer up`
rebuilds it. The devcontainer CLI runs `env` first (initializeCommand) from the CLI, the editor and
CI alike, so it is also where the image's devkit-core pin is proven before a build. Stdlib only;
needs docker (with compose), git and, to start the container, the devcontainer CLI (or npx) on
the host. A command in a running one is a `docker exec` (`direct`, D221), the CLI's only if that
can't be made exactly as it would.

A `run` that is stopped (Ctrl-C, `kill`, `timeout`, a closed terminal) stops its command in the
devcontainer too, with all that command started (except a program that both detaches itself and
clears its environment), and returns when that has ended. SIGKILL can't be caught: `make down`
stops what it leaves behind.

A Docker that gives no answer ends the command with an error (`ask`, `wait`); a slow step doesn't.

With IS_HEADLESS_HOOK=1 (a caller that can't wait, such as a Claude Code hook) `run` and `up` build,
pull, create and start nothing: a dev container that isn't up and current is an error, at once. That
isn't promised for `env` and `bootstrap`, which set a checkout up: they may write first.

`run` takes options before its command (make/bridge.mk makes them from project.mk): --env=NAME
passes the host's variable on, if it is set; --secret=NAME=op://<vault>/<item>/<field> gives the
command a secret from 1Password, over a pipe (`hand_over`). --private-env=NAME uses the same
pipe for an optional value from the host environment alone.
"""

import collections
import contextlib
import dataclasses
import fcntl
import fnmatch
import hashlib
import http.client
import json
import os
import queue
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import IO, Any

# Of the host, said here alone (make/bridge.mk reads this line). For an older Python to say it, this
# file has to parse there: no syntax newer than 3.8's, so no `match`.
NEEDS_PYTHON = (3, 12)
if sys.version_info < NEEDS_PYTHON:
    where = "devcontainer" if os.environ.get("IN_DEVCONTAINER") == "1" else "host"
    sys.exit(
        f"dev.py: the {where} needs Python "
        + "{}.{} or later".format(*NEEDS_PYTHON)
        + ", and python3 is {}.{}.{}".format(*sys.version_info)
        + f" ({sys.executable}): put a newer one first on PATH"
    )

ROOT = Path(__file__).resolve().parents[1]
# renovate: datasource=npm depName=@devcontainers/cli
DEVCONTAINER_CLI_VERSION = "0.91.0"
# What the dev container is built from: a change to any of these rebuilds it (S1).
HASHED = (".devcontainer/**/*", "compose.yaml", "*/services.yaml")
# Container ports the dev servers listen on, in any of this checkout's services; Docker assigns
# the host side (no fixed host ports).
DEV_PORTS = {
    "8000": "app (REST /api, /docs, MCP /mcp)",
    "8001": "docs",
    "5173": "web (Vite; /api and /mcp proxied to the app)",
}
# Images built for a checkout outside compose (the smoke test's) carry this label, valued with the
# checkout's path, so `clean` finds them.
CHECKOUT_LABEL = "template-core.checkout"
# Where compose.yaml mounts a venv inside the checkout, for the editor (.vscode/settings.json).
VENV_MOUNT = re.compile(r"^ *target: \$\{DEV_WORKSPACE:[^}]*\}/(\S+/\.venv)$", re.MULTILINE)
UV_SHARED_VOLUME = "uv-shared"
SHARED_VOLUMES = (UV_SHARED_VOLUME, "pnpm-store")
APP_PORT = 8000  # of the app's dev server, in the devcontainer
# `dk` on the host (`make repo-check|apply`: an admin gh token never enters the container, OD-9),
# at the commit the dev image installs: the pin has one home, .devcontainer/Dockerfile, with its
# release tag in the renovate comment on the line above.
DEVKIT_CORE = "https://github.com/code-is-magic/devkit-core"
DEVKIT_PIN = re.compile(
    r"^# +renovate: .*\bversion=(\S+)\nARG DEVKIT_CORE_REF=([0-9a-f]{40})$", re.MULTILINE
)
DEVKIT_INSTALL = "git+" + DEVKIT_CORE + "@${DEVKIT_CORE_REF}"
DEVKIT_USES = 2  # of that variable's name, the pin and the install: another could change either
# The pins proven so far, in the home directory: shared by every checkout and worktree, never part
# of a repo's content, and not mounted in the devcontainer (the git dir is).
DEVKIT_VERIFIED = Path(".cache", "template-core", "devkit-verified")
DEVKIT_TIMEOUT_S = 20
# `dk repo apply` deletes every ruleset that no file declares. These alone it may delete without
# being told: the template's own, of a stack that was removed.
OWN_RULESETS = {"ci-ansible", "ci-deploy", "ci-python", "ci-web"}
DELETE_RULESET = "--delete-ruleset"
# Git may ask nobody for a login: no terminal, no askpass program (an editor sets one), no ssh one.
GIT_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS_REQUIRE": "never"}
# For Docker to answer one simple question. A healthy one took up to 30 s on an overloaded Mac, and
# that must not fail a commit: twice as long.
DOCKER_LIMIT_S = 60
DOCKER_NOTICE_S = 10  # and until a line says that it is being waited for
# With IS_HEADLESS_HOOK=1, how long Docker has to say whether the dev container is ready.
HEADLESS_TIMEOUT_S = 3
# Claude Code waits 30 s for an MCP server's first answers (MCP_TIMEOUT).
MCP_ANSWER_S = 25
MCP_LIMIT_S = 5 * 60  # for an app to get healthy; after it, an answer says that a step takes long
MCP_LOG = "/tmp/serve.log"  # ruff: ignore[hardcoded-temp-file] the app's own, in the devcontainer
MCP_TOOL = {  # the bridge's only one, until the app's are there
    "name": "connect_app",
    "description": (
        "Connect to this project's app. Its own tools are missing from this list until then. If it"
        " isn't up, this starts its containers, which stay up, and it may ask the user for a"
        " 1Password approval. If a step isn't done yet, call this again in a minute."
    ),
    "inputSchema": {"type": "object"},
}
# `bootstrap`: how long every first CI run may take to appear after the push, and to finish; how
# often it asks, and how many `gh` failures in a row it rides out while asking.
CI_APPEAR_TIMEOUT_S = 120
CI_FINISH_TIMEOUT_S = 45 * 60
CI_POLL_S = 10
CI_RERUN_WAIT_S = 60  # ghcr may still be setting up the new package: let it settle
CI_GH_TRIES = 3
CI_LIST_LIMIT = 200
CI_GREEN = {"success", "skipped", "neutral"}
# The only job bootstrap reruns, once: the devcontainer image-cache push (workflows-python's `image`
# job), when it is the first attempt's sole failure, it failed (not timed out or was cancelled) and
# its log shows ghcr denying the push, as ghcr can on a new repo's first push while the package's
# permissions settle. A log that also shows a build or pull failure, every other job and any
# other failure of this one are never retried. https://github.com/Richard-Lynch/template-core/issues/222
CI_RETRY_JOB = "devcontainer image (cache)"
# What devcontainers/ci prints when ghcr denies the push, as in
# https://github.com/Richard-Lynch/finances/actions/runs/50321100541.
CI_PUSH_DENIED = re.compile(r"\berror from registry: denied\b", re.IGNORECASE)
CI_BUILD_FAILED = re.compile(r"failed to solve|failed to build|pull access denied", re.IGNORECASE)
# Workflows whose failure on the first commit is a named warning, not a failure, when only these
# jobs failed and their log shows the reason: a library's release publishes its first version,
# which PyPI refuses until its trusted publishers are set up (its later jobs are then skipped).
CI_WARN_ONLY = {
    "release": (
        {"testpypi", "pypi"},
        re.compile(r"`invalid-publisher`: valid token, but no corresponding publisher"),
        (
            "it publishes once the PyPI trusted publishers are set up: "
            "https://github.com/Richard-Lynch/template-core#releasing-a-library-to-pypi"
        ),
    ),
}
# The addresses GitHub gives an account instead of its real one (`[ID+]USERNAME@`, or a bot's), and
# its own as the committer of a merge made on github.com: safe in a public history.
# https://docs.github.com/en/account-and-profile/reference/email-addresses-reference
NOREPLY = re.compile(
    r"(?:(?:\d+\+)?[a-z\d_-]+(?:\[bot\])?@users\.noreply\.|noreply@)github\.com",
    re.IGNORECASE | re.ASCII,  # ASCII: no look-alike letters
)
# `git -c` options that push over https with gh's login, for the push right after `gh repo create`,
# as its --push does. For this command git asks gh and nothing else (the empty value drops the
# owner's helpers, which would also be told to store gh's token). git runs the helper itself, so the
# token is never in our hands.
# https://github.com/cli/cli/blob/v2.107.0/git/client.go#L136
GH_LOGIN = (
    *("-c", "credential.https://github.com.helper="),
    *("-c", "credential.https://github.com.helper=!gh auth git-credential"),
)
# Git's per-invocation environment, set for hooks: `commit -a` / `commit <paths>` stage into
# index.lock or a temporary index (GIT_INDEX_FILE), and a worktree's GIT_DIR is in the main
# checkout. Forwarded so a hook run in the devcontainer sees the same repository state; the paths
# resolve there (the checkout and, for a worktree, the common .git are mounted at their host paths:
# compose.yaml's DEV_WORKSPACE and DEV_GIT_COMMON). An explicit list: the rest of the host's
# environment stays on the host.
GIT_ENV = (
    "GIT_INDEX_FILE",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_QUARANTINE_PATH",
    "GIT_PREFIX",
)
# What a project can't pass on or fill from 1Password: the devcontainer has its own (the shell's,
# the image's and compose.yaml's, git's above, make's and this file's), and the host's break it.
RESERVED = re.compile(
    r"PATH|HOME|USER|LOGNAME|SHELL|SHLVL|PWD|OLDPWD|HOSTNAME|TMPDIR|ENV|BASH_ENV|LD_\w+|DYLD_\w+"
    r"|GIT_(INDEX_FILE|DIR|WORK_TREE|COMMON_DIR|\w*OBJECT_DIRECTOR\w+|QUARANTINE_PATH|PREFIX)"
    r"|GIT_CONFIG_\w+|(GNU)?MAKEFLAGS|MFLAGS|MAKELEVEL|MAKEFILES|MAKEOVERRIDES"
    r"|IN_DEVCONTAINER|IS_HEADLESS_HOOK|DEV_RUN_STATUS|CHECKOUT_ID|DOCKER_HOST"
    r"|UV_(PYTHON_\w+|TOOL_\w+|PROJECT_ENVIRONMENT|CACHE_DIR|LINK_MODE)|PYTHONHOME|PYTHONPATH"
    r"|PYTHONDONTWRITEBYTECODE|RUFF_CACHE_DIR|COVERAGE_FILE|PREK_HOME|pnpm_config_store_dir"
    r"|NPM_CONFIG_UPDATE_NOTIFIER"
)
OP_LIMIT_S = 60  # for 1Password to give all of a call's secrets, with you approving its prompt
HANDOVER_S = 60  # for a command's secrets to reach it, once it is being started
# A bridged command runs under this wrapper, which writes its exit status to a file in the git dir
# (mounted at its host path; never tracked). Under docker-outside-of-docker's socat proxy the CLI's
# stream can be cut early and `devcontainer exec` still exits 0, with the command unfinished; a
# missing status is that, never a pass (a hook must not pass a check that never ran).
#
# That file's path, unique to the call, is in the environment of everything the command starts, so
# it is also how `stop` finds those processes. The wrapper outlives a signal sent to all of them
# (`trap :`, which its command doesn't inherit), so the output stays connected until the command
# has ended. The file is there, empty, once the command begins. Without its directory the call was
# stopped before that: the wrapper starts nothing.
STATUS_VAR = "DEV_RUN_STATUS"
IDLE_MARKER = "/dev/shm/template-core-stopping"  # ruff: ignore[hardcoded-temp-file] per-container marker
IDLE_MESSAGE = (
    "dev.py: the devcontainer is just stopping, as nobody used it: run this again in a few seconds"
)
GONE_MESSAGE = (
    "dev.py: the devcontainer stopped before the command could begin (is it stopping, or was it "
    "brought down?): run it again"
)
IDLE_DEFAULT_MINUTES = 60
IDLE_DIGITS = 6  # more would overflow the watcher's shell arithmetic and stop the stack at once
WRAPPER = (
    f'if [ -e "{IDLE_MARKER}" ]; then echo "{IDLE_MESSAGE}" >&2; '
    'echo 75 > "$DEV_RUN_STATUS"; exit 75; fi; '
    'trap : INT TERM HUP QUIT; { true > "$DEV_RUN_STATUS"; } 2>/dev/null || exit 1; '
    '"$@"; { echo "$?" > "$DEV_RUN_STATUS"; } 2>/dev/null'
)
EXIT_STATUS = ["sh", "-c", WRAPPER, "sh"]
# This file's own part in the devcontainer (`stop`, `send`, `receive`, `relay`).
IN_CONTAINER = ["python3", str(ROOT / "tools" / "dev.py")]
# The signals that end a host command (Ctrl-C, `kill` or `timeout`, a closed terminal, Ctrl-\). No
# client passes them on: Docker ends an exec's client alone, and its command runs on.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
STOP_GRACE_S = 10  # to end by itself, as `docker stop` gives; then it is killed
STOP_KILL_S = 2
STOP_LIMIT_S = 20  # for all of it, a Docker that doesn't answer included
STOP_CLI_S = 2  # for the CLI to show the last output, once its command has ended
# `devcontainer exec` is about a second of node and config reading, each time, in front of a
# `docker exec` of 0.05 s (https://github.com/Richard-Lynch/template-core/issues/570). So a command
# in a running container gets that `docker exec` from here (`direct`), made as the CLI makes it
# (0.91's `exec`, read for this): `-u` the merged config's remoteUser, else the image's user; `-w`
# the config's workspaceFolder; `-t` if stdin and stdout are terminals; and as the environment, the
# container's, then what the user's shell has (userEnvProbe), then --remote-env, then the config's
# remoteEnv, which wins. Any case that isn't matched exactly is the CLI's to run (`direct` says
# None): never a guess.
METADATA_KEYS = ("remoteUser", "remoteEnv", "userEnvProbe")  # of the config, as the CLI reads them
PROBE_FLAGS = {"loginInteractiveShell": "-lic", "loginShell": "-lc", "interactiveShell": "-ic"}
PROBE_S = 10  # for the user's shell to say its environment, as long as the CLI waits for it
# In the container: the user's shell, as the CLI picks it ($SHELL, else the passwd entry's, else
# sh), says its environment between two marks, so that what a profile prints is not part of it.
PROBE = (
    'shell=${SHELL:-$(getent passwd "$(id -u)" | cut -d: -f7)}; shell=${shell:-/bin/sh};'
    " case ${shell##*/} in pwsh*) exit 97 ;; esac;"
    ' exec "$shell" "$1" "echo -n $2; cat /proc/self/environ; echo -n $2"'
)


class DevError(Exception):
    """A host-side step failed."""


class SilentDockerError(DevError):
    """Docker gives no answer, so nothing that waits for it will end."""

    def __init__(self) -> None:
        super().__init__(
            f"Docker gave no answer in {DOCKER_LIMIT_S}s: if `docker ps` hangs too, restart Docker"
            " (that stops every project's containers), then run this again"
        )


class Interrupted(BaseException):
    """One of STOP_SIGNALS arrived. Not an Exception: nothing may take it for a failure."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def in_devcontainer() -> bool:
    return os.environ.get("IN_DEVCONTAINER") == "1"


def headless() -> bool:
    return os.environ.get("IS_HEADLESS_HOOK") == "1"


def not_ready(why: str, fix: str = "make up") -> DevError:
    """The one line a headless caller gets instead of a wait."""
    return DevError(f"{why}; IS_HEADLESS_HOOK=1 doesn't wait for that: run `{fix}` yourself")


def cli() -> list[str]:
    """The devcontainer CLI: on PATH, else the pinned version through npx (headless: if cached)."""
    if shutil.which("devcontainer"):
        return ["devcontainer"]
    if shutil.which("npx"):
        offline = ["--offline"] if headless() else []
        return ["npx", "--yes", *offline, f"@devcontainers/cli@{DEVCONTAINER_CLI_VERSION}"]
    msg = "needs the devcontainer CLI or npx (node) on the host"
    raise DevError(msg)


def note(what: str) -> None:
    print(f"dev.py: {what}", file=sys.stderr, flush=True)


def ask(*argv: str) -> subprocess.CompletedProcess[str]:
    """The outcome of a command that only answers. Docker's client has no limit: it gets one.

    But not a `docker exec`, which takes as long as its command: the caller limits it (`stop`).
    """
    docker = argv[0] == "docker" and argv[1] != "exec"
    notice = threading.Timer(DOCKER_NOTICE_S, note, ["Docker hasn't answered yet: waiting"])
    if docker:
        notice.start()
    try:
        limit = DOCKER_LIMIT_S if docker else None
        return subprocess.run(
            argv, capture_output=True, text=True, check=False, cwd=ROOT, timeout=limit
        )
    except subprocess.TimeoutExpired:
        raise SilentDockerError from None
    finally:
        notice.cancel()


def wait(
    process: subprocess.Popen[Any], what: str, begun: Callable[[], bool] = lambda: False
) -> int:
    """The exit code of a step that needs Docker, however long it takes: ``what`` is waited for.

    Every DOCKER_LIMIT_S, Docker is asked a simple question; without an answer until then, a second
    time beside it. If neither has one the next time, the step is given up; but not once the
    command itself has ``begun``: it may work all the same, so there is only a word of it, after
    1, 2, 4, 8... of these times.
    """
    questions: list[subprocess.Popen[bytes]] = []
    silent, start = 0, time.monotonic()
    try:
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                return process.wait(DOCKER_LIMIT_S)
            answered = any(question.poll() is not None for question in questions)
            silent = 0 if answered or not questions else silent + 1
            if not begun():
                if silent > 1:
                    raise SilentDockerError
                note(f"still waiting for {what} ({time.monotonic() - start:.0f}s)")
            elif silent.bit_count() == 1:
                note("Docker doesn't answer: the command may be lost, Ctrl-C ends the wait for it")
            if answered:
                drop(questions)
            if not questions[1:]:
                out = subprocess.DEVNULL
                questions.append(subprocess.Popen(["docker", "ps", "-q"], stdout=out, stderr=out))
    finally:
        drop(questions)


def drop(questions: list[subprocess.Popen[bytes]]) -> None:
    while questions:
        questions[-1].kill()
        questions.pop().wait()


def watched(argv: Sequence[str], what: str, stdout: IO[str] | int | None = None) -> int:
    """Run a step that needs Docker (`wait`): its exit code. An error or a signal ends it."""
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout, cwd=ROOT)
    try:
        return wait(process, what)
    finally:
        end(process)


def end(process: subprocess.Popen[Any], signum: int = signal.SIGKILL) -> None:
    """Signal ``process``, if it still runs, and all that it started, which would outlive it."""
    if process.poll() is not None:
        return
    found, children = [process.pid], collections.defaultdict[int, list[int]](list)
    with contextlib.suppress(OSError):  # no `ps`
        for line in ask("ps", "-A", "-o", "pid=,ppid=").stdout.splitlines():
            pid, parent = map(int, line.split())
            children[parent].append(pid)
    for pid in found:
        found.extend(children[pid])
    for pid in found:
        with contextlib.suppress(OSError):  # it has ended
            os.kill(pid, signum)


def capture(*argv: str) -> str:
    result = ask(*argv)
    if result.returncode != 0:
        msg = f"{' '.join(argv)} failed ({result.returncode}): {result.stderr.strip()}"
        raise DevError(msg)
    return result.stdout.strip()


def project_name_for(root: Path) -> str:
    """A checkout's compose project, derived from its absolute path."""
    base = re.sub(r"[^a-z0-9_-]", "", root.name.lower()).lstrip("-_") or "repo"
    return f"{base}-{hashlib.sha256(str(root).encode()).hexdigest()[:8]}"


def project_name() -> str:
    return project_name_for(ROOT)


def config_hash() -> str:
    """A hash of every file the dev container is built from."""
    digest = hashlib.sha256()
    for path in sorted({p for pattern in HASHED for p in ROOT.glob(pattern) if p.is_file()}):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def git_common_dir() -> Path:
    """The git directory, which for a worktree lives in its main checkout (outside ROOT)."""
    result = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    return Path(result.stdout.strip()) if result.returncode == 0 else ROOT


def idle_stop_minutes() -> int:
    """Machine git config wins over the project's answer; old projects use the default."""
    config = subprocess.run(
        ["git", "config", "--show-origin", "--get", "template-core.idleStopMinutes"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if config.returncode not in (0, 1):
        msg = "can't read template-core.idleStopMinutes from git config"
        raise DevError(msg)
    if config.returncode == 0:
        origin, _, value = config.stdout.rstrip("\n").partition("\t")
        setting, where = "template-core.idleStopMinutes", f"git config, {origin}"
    else:
        answers = ROOT / ".copier-answers.yml"
        text = answers.read_text() if answers.is_file() else ""
        match = re.search(r"^idle_stop_minutes:[ \t]*(.*)$", text, re.MULTILINE)
        value = match.group(1).strip() if match else str(IDLE_DEFAULT_MINUTES)
        setting, where = "idle_stop_minutes", str(answers) if match else "the default"
    if not re.fullmatch("[0-9]+", value) or len(value) > IDLE_DIGITS:
        msg = (
            f"{setting} is {value!r} (set in {where}): expected a whole number of minutes, "
            f"0 to {'9' * IDLE_DIGITS} (0 never stops the stack)"
        )
        raise DevError(msg)
    return int(value)


def kept_idle_minutes() -> int:
    """The value .env has now (the default if none): `down` and `clean` don't need the setting."""
    path = ROOT / ".env"
    text = path.read_text() if path.is_file() else ""
    found = re.search(r"^IDLE_STOP_MINUTES=([0-9]+)$", text, re.MULTILINE)
    return int(found[1]) if found else IDLE_DEFAULT_MINUTES


def env_file(*, validate_idle: bool = True) -> str:
    # DEV_WORKSPACE is the path exactly as the devcontainer CLI names it (no symlinks resolved).
    return (
        f"COMPOSE_PROJECT_NAME={project_name()}\n"
        f"CONFIG_HASH={config_hash()}\n"
        f"DEV_WORKSPACE={ROOT}\n"
        f"DEV_GIT_COMMON={git_common_dir()}\n"
        f"IDLE_STOP_MINUTES={idle_stop_minutes() if validate_idle else kept_idle_minutes()}\n"
    )


def compose(*argv: str) -> list[str]:
    return ["docker", "compose", "--project-directory", str(ROOT), *argv]


def compose_down(*flags: str, quiet: bool = False) -> None:
    """`compose down` this project, then its old default network.

    compose removes only the networks the current compose.yaml declares: a checkout whose `dev` now
    runs on Docker's default bridge (no db or web) would keep the network it made before, and each
    takes one of the daemon's few address pools
    (https://github.com/Richard-Lynch/template-core/issues/193). Best effort: gone already, or
    still in use by a container compose does not know about.
    """
    out = sys.stderr if quiet else None
    INSPECTED.clear()
    if code := watched(compose("down", *flags), "the containers to stop", out):
        msg = f"docker compose down failed ({code})"
        raise DevError(msg)
    ask("docker", "network", "rm", f"{project_name()}_default")


# What `dev_container` found out about the container of this checkout, for the same run to use (the
# readiness check has asked Docker already, and a headless caller may not ask again, D174): the
# `docker inspect` of it, as it was. Dropped when this run changes the container.
INSPECTED: dict[str, Any] = {}


def dev_container() -> dict[str, str] | None:
    """The labels of this project's dev container, running or stopped, if there is one."""
    ids = capture(
        "docker",
        "ps",
        "--all",
        "--quiet",
        "--filter",
        f"label=com.docker.compose.project={project_name()}",
        "--filter",
        "label=com.docker.compose.service=dev",
    ).split()
    if not ids:
        return None
    INSPECTED.clear()
    INSPECTED.update(json.loads(capture("docker", "inspect", ids[0]))[0])
    return INSPECTED["Config"]["Labels"] or {}


def outdated() -> str | None:
    """Why this project's dev container has to be recreated; None if it needn't, or none exists."""
    labels = dev_container()
    if labels is None:
        return None
    if labels.get("config_hash") != config_hash():
        return "its config changed"
    # Started by `docker compose up` rather than the devcontainer CLI: `exec` can't find it (S1).
    if "devcontainer.local_folder" not in labels:
        return "it was not started by the devcontainer CLI"
    return None


def helper_image() -> str:
    """The pinned dev base image is also the volume helper's image."""
    dockerfile = ROOT / ".devcontainer" / "Dockerfile"
    try:
        source = dockerfile.read_text()
    except OSError as exc:
        msg = f"cannot read {dockerfile}: {exc}"
        raise DevError(msg) from exc
    digest = r"sha256:[0-9a-f]{64}"
    match = re.search(rf"^FROM (debian:[^\s@]+@{digest}) AS dev$", source, re.MULTILINE)
    if not match:
        msg = f"{dockerfile}: pinned Debian dev base image not found"
        raise DevError(msg)
    return match[1]


def valid_checkout_id(project: str) -> bool:
    return (
        bool(project) and project not in (".", "..") and "/" not in project and "\\" not in project
    )


def run_shared_helper(script: str, project: str, *args: str) -> None:
    if not valid_checkout_id(project):
        msg = "invalid checkout id: expected one non-empty path component"
        raise DevError(msg)
    command = [
        "docker",
        "run",
        "--rm",
        "--mount",
        f"source={UV_SHARED_VOLUME},target=/uv",
        helper_image(),
        "sh",
        "-c",
        script,
        "sh",
        project,
        *args,
    ]
    if watched(command, "the shared environment helper"):
        msg = "shared environment helper failed; Docker's error is above"
        raise DevError(msg)


def make_shared_environment() -> None:
    script = (
        'mkdir -p /uv/cache /uv/envs "/uv/envs/$1/venv" '
        '"/uv/envs/$1/ansible-venv" && '
        'chown root:root /uv/cache /uv/envs "/uv/envs/$1" '
        '"/uv/envs/$1/venv" "/uv/envs/$1/ansible-venv" && '
        'chmod 0755 /uv/envs "/uv/envs/$1" && '
        'chmod 1777 /uv/cache "/uv/envs/$1/venv" "/uv/envs/$1/ansible-venv" && '
        'printf "%s\\n" "$2" > "/uv/envs/$1/checkout"'
    )
    run_shared_helper(script, project_name(), str(ROOT))


def remove_shared_environment(project: str) -> None:
    run_shared_helper('rm -rf -- "/uv/envs/$1"', project)


def old_volumes() -> None:
    """Remove this project's pre-shared environments; Docker reports volumes still in use."""
    for name in ("venv", "ansible-venv"):
        volumes = capture(
            "docker",
            "volume",
            "ls",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={project_name()}",
            "--filter",
            f"label=com.docker.compose.volume={name}",
        ).split()
        for volume in volumes:
            result = ask("docker", "volume", "rm", volume)
            if result.returncode:
                print(f"volume {volume}: kept: {result.stderr.strip()}", file=sys.stderr)


def env() -> None:
    """Before a start (initializeCommand): refresh and prepare shared volumes."""
    for volume in SHARED_VOLUMES:
        capture("docker", "volume", "create", volume)
    refresh()
    make_shared_environment()
    old_volumes()


def make_mount_points() -> None:
    """The directories in the checkout that compose.yaml mounts a venv on.

    Docker makes a missing one itself, on Linux as root: `make editor` could then not write its own
    environment there. Only below a project that is there: `make setup` says when one is missing.
    """
    config = ROOT / "compose.yaml"
    for mount in VENV_MOUNT.findall(config.read_text()) if config.is_file() else ():
        if (ROOT / mount).parent.is_dir():
            (ROOT / mount).mkdir(exist_ok=True)


def refresh(*, validate_idle: bool = True) -> None:
    """Write .env and the venvs' mount points, and drop a stale dev container so it is rebuilt."""
    make_mount_points()
    path = ROOT / ".env"
    body = env_file(validate_idle=validate_idle)
    if not path.is_file() or path.read_text() != body:
        path.write_text(body)
    if why := outdated():
        print(f"dev.py: recreating the dev container ({why})", file=sys.stderr)
        compose_down("--remove-orphans", quiet=True)


def config_file() -> Path:
    """The devcontainer configuration of this checkout."""
    return ROOT / ".devcontainer" / "devcontainer.json"


def container_id(*only: str) -> str | None:
    """This checkout's running devcontainer, if any. Paused ones count, unless ``only`` says not.

    By both labels the devcontainer CLI looks it up by: a second devcontainer of this folder
    (`.devcontainer/<name>/`) has the same folder and another config file.
    """
    folder = f"label=devcontainer.local_folder={ROOT}"
    config = f"label=devcontainer.config_file={config_file()}"
    ids = capture("docker", "ps", "--quiet", "--filter", folder, "--filter", config, *only)
    return ids.splitlines()[0] if ids else None


@contextlib.contextmanager
def within(seconds: int) -> Generator[None]:
    """One limit for all the calls in the block together: a TimeoutError (an OSError) after it."""

    def late(*_: object) -> None:
        msg = f"no answer in {seconds}s"
        raise TimeoutError(msg)

    signal.signal(signal.SIGALRM, late)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)


def require_ready() -> None:
    """Fail unless the dev container is up and current. Only asks Docker, for a few seconds."""
    try:
        with within(HEADLESS_TIMEOUT_S):
            why = outdated()
            running = container_id("--filter", "status=running")
            stuck = not running and container_id()
    except (DevError, OSError) as error:  # OSError: too late, or no docker at all
        msg = f"can't ask Docker for the devcontainer ({' '.join(str(error).split())})"
        raise not_ready(msg) from error
    if why:
        msg = f"the devcontainer has to be recreated ({why})"
        raise not_ready(msg)
    if stuck:  # `make up` alone takes it for a running one
        msg = "the devcontainer is paused or restarting"
        raise not_ready(msg, "make down up")
    if not running:
        msg = "the devcontainer isn't running"
        raise not_ready(msg)


def up() -> None:
    """Start the devcontainer if it is not running. Progress goes to stderr: stdout stays clean."""
    devkit_ref()  # before any docker call
    if headless():
        require_ready()
        return
    refresh()
    if container_id():
        return
    argv = [*cli(), "up", "--workspace-folder", str(ROOT)]
    INSPECTED.clear()
    if code := watched(argv, "the devcontainer to start", sys.stderr):
        msg = f"devcontainer up failed ({code})"
        raise DevError(msg)


def interrupted(signum: int, _: object) -> None:
    """Raise the first of STOP_SIGNALS where it arrived; the others are the same request.

    `timeout` and make each send it again, to the process or to its group, and so does a second
    Ctrl-C: out of that group, none of them can stop the stopping.
    """
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    with contextlib.suppress(PermissionError):  # a session's leader has a group of its own
        os.setpgrp()
    raise Interrupted(signum)


@dataclasses.dataclass
class Call:
    """One call into the devcontainer: its status file, and the CLI that runs its command."""

    status: Path
    client: subprocess.Popen[bytes] | None = None
    via: str = "the devcontainer CLI"  # what runs the command, for an error to name
    container: str | None = None  # the one that `direct` runs in, which a handover uses too


def probe_mark(status: Path) -> Path:
    """The mark of a call's shell probe: its own, so that ending a slow one doesn't end the call.

    Nobody makes this path: `stop` takes the processes that have it, and its directory is none.
    """
    return status.parent / "probe" / "status"


@contextlib.contextmanager
def call() -> Generator[Call]:
    """A new call. One of STOP_SIGNALS or an error, anywhere in the block, ends what it started."""
    with tempfile.TemporaryDirectory(prefix="dev-run-", dir=git_common_dir()) as scratch:
        this = Call(Path(scratch) / "status")
        try:
            try:
                yield this
            except SilentDockerError:  # the command hasn't begun, and now it can't: no `stop`
                raise
            except Exception:
                stop(this.status, signal.SIGTERM, probe_mark(this.status))
                raise
        except Interrupted as stopped:  # no second one comes: `interrupted` ignores the others
            stop(this.status, stopped.signum, probe_mark(this.status))
            raise
        finally:
            if this.client:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    this.client.wait(STOP_CLI_S)
                end(this.client)


@dataclasses.dataclass
class FromHost:
    """What a command gets from the host's environment, and from 1Password, besides GIT_ENV."""

    names: list[str] = dataclasses.field(default_factory=list)
    private: list[str] = dataclasses.field(default_factory=list)
    references: dict[str, str] = dataclasses.field(default_factory=dict)  # by the secret's name


def from_host(args: Sequence[str]) -> tuple[FromHost, list[str]]:
    """`run`'s options, and the command after them."""
    asked, command = FromHost(), list(args)
    while command and command[0].startswith(("--env=", "--secret=", "--private-env=")):
        option, name, *reference = command.pop(0).split("=", 2)
        is_name = re.fullmatch(r"[A-Za-z_]\w*", name, re.ASCII)
        if not is_name or RESERVED.fullmatch(name) or (option != "--secret" and reference):
            msg = (
                f"`{name}` can't be passed into the devcontainer: it is no variable's name, or one"
                " that the devcontainer sets itself (project.mk: FORWARD_ENV, SECRETS_FOR_...)"
            )
            raise DevError(msg)
        if option == "--private-env":
            asked.private.append(name)
            continue
        if option == "--env":
            asked.names.append(name)
            continue
        asked.references[name] = "".join(reference).strip()  # a comment in project.mk leaves some
        # Not shown, as it may be the value. Too short, too: make has cut it off at a `#`.
        if not re.fullmatch(r"op://[^/]+/[^/]+/.+", asked.references[name]):
            msg = f"SECRET_{name} has to be where 1Password keeps it (op://<vault>/<item>/<field>)"
            raise DevError(msg)
    if set(asked.names).intersection(asked.private):
        msg = "a private environment variable cannot also be in FORWARD_ENV"
        raise DevError(msg)
    return asked, command


def require_op(asked: FromHost, command: Sequence[str]) -> None:
    """Fail at once if 1Password is needed and can't be asked here. A variable that is set wins."""
    names = ", ".join(name for name in asked.references if not os.environ.get(name))
    if not names:
        return
    if headless():
        msg = f"1Password may ask you before it gives {names}"
        raise not_ready(msg, " ".join(command[:2]))
    if os.environ.get("CI") in {"1", "true"}:
        msg = f"{names} isn't set: CI doesn't ask 1Password, set it from a secret of the job"
        raise DevError(msg)
    if not shutil.which("op"):
        msg = (
            f"{names} comes from 1Password, and its CLI (`op`) isn't installed on this host:"
            " https://developer.1password.com/docs/cli/get-started"
        )
        raise DevError(msg)


def op_read(name: str, reference: str) -> str:
    """The secret at ``reference``. An error never has its value, whatever `op` printed."""
    print(f"dev.py: asking 1Password for {name}", file=sys.stderr)
    # Its debug log would be in the error below; its JSON format isn't the value.
    env = {k: v for k, v in os.environ.items() if k not in {"OP_DEBUG", "OP_FORMAT"}}
    argv = ["op", "read", "--no-newline", reference]
    # In this session: 1Password remembers your approval by terminal.
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False, env=env)
    value = done.stdout.decode(errors="surrogateescape")
    if done.returncode != 0:
        why = done.stderr.decode(errors="replace")
        why = " ".join((why.replace(value, "***") if value else why).split())
        msg = f"1Password didn't give {name} ({reference}): {why or f'op exited {done.returncode}'}"
        raise DevError(msg)
    if not value or "\0" in value:
        msg = f"{name} ({reference}) is empty in 1Password, or isn't text"
        raise DevError(msg)
    return value


def resolve(asked: FromHost) -> dict[str, str]:
    """The secrets by name: from the host's environment if set there, else from 1Password."""
    found = {name: os.environ[name] for name in asked.references if os.environ.get(name)}
    if found:
        names = ", ".join(found)
        print(f"dev.py: {names}: already set here, 1Password isn't asked", file=sys.stderr)
    try:
        with within(OP_LIMIT_S):
            missing = {n: r for n, r in asked.references.items() if n not in found}
            private = {n: os.environ[n] for n in asked.private if n in os.environ}
            return private | found | {n: op_read(n, r) for n, r in missing.items()}
    except TimeoutError as error:
        msg = (
            f"1Password gave no answer in {OP_LIMIT_S}s: is its app unlocked, its prompt approved?"
        )
        raise DevError(msg) from error
    except OSError as error:
        msg = f"can't run 1Password's CLI (`op`): {error.strerror}"
        raise DevError(msg) from error


def execute(
    command: Sequence[str],
    this: Call,
    *,
    names: Sequence[str] = (),
    secrets: dict[str, str] | None = None,
) -> int:
    """Run ``command`` in the devcontainer as part of ``this`` call: the CLI's exit code.

    ``names``: variables to pass on besides GIT_ENV. ``secrets``: given to the command alone, never
    in an argument.
    """
    given = [name for name in (*GIT_ENV, *names) if name in os.environ]
    env = [f"--remote-env={name}={os.environ[name]}" for name in given]
    env.append(f"--remote-env={STATUS_VAR}={this.status}")
    if secrets:
        command = [*IN_CONTAINER, "receive", *command]
    remote = {name: os.environ[name] for name in given} | {STATUS_VAR: str(this.status)}
    plan = direct(remote, this.status)
    if isinstance(plan, Direct):
        return run_direct(plan, [*EXIT_STATUS, *command], this, secrets)
    if plan:
        note(f"{plan}: the devcontainer CLI runs it")
    this.via = "the devcontainer CLI"
    argv = [*cli(), "exec", "--workspace-folder", str(ROOT), *env, *EXIT_STATUS, *command]
    this.client = subprocess.Popen(argv)
    if secrets:
        hand_over(secrets, this)
    return wait(this.client, "the command to begin", this.status.exists)


@dataclasses.dataclass
class Direct:
    """What `docker exec` is given for a command, made as `devcontainer exec` would."""

    prefix: list[str]  # up to and with the container, before the command
    env: dict[str, str]  # to add to the container's own
    inline: dict[str, str] = dataclasses.field(default_factory=dict)  # those a file can't hold


def jsonc(text: str) -> Any:  # ruff: ignore[any-type] whatever a config file holds, checked by use
    """JSON with comments and trailing commas, which devcontainer.json is."""
    out: list[str] = []
    i, quoted = 0, False
    while i < len(text):
        char = text[i]
        if quoted:
            out.append(char)
            if char == "\\":
                out.append(text[i + 1 : i + 2])
                i += 1
            quoted = char != '"'
        elif char == '"':
            out.append(char)
            quoted = True
        elif text.startswith("//", i):
            i = text.find("\n", i) if "\n" in text[i:] else len(text)
            continue
        elif text.startswith("/*", i):
            i = text.find("*/", i) + 2 if "*/" in text[i:] else len(text)
            continue
        else:
            if char in "}]":  # a trailing comma
                at = len(out) - 1
                while at >= 0 and out[at].isspace():
                    at -= 1
                if at >= 0 and out[at] == ",":
                    del out[at]
            out.append(char)
        i += 1
    return json.loads("".join(out))


def substituted(value: object, env: dict[str, str], local: dict[str, str]) -> str | None:
    """``value`` with `${containerEnv:NAME}` and the `local` variables filled in.

    None if it isn't text or has another variable: the CLI knows more of them than this does.
    """
    if not isinstance(value, str):
        return None

    def fill(found: re.Match[str]) -> str:
        kind, _, rest = found[1].partition(":")
        name, _, default = rest.partition(":")
        if kind == "containerEnv":
            return env.get(name, default)
        return local.get(kind, found[0])

    done = re.sub(r"\$\{([^}]*)\}", fill, value)
    return None if "${" in done else done


def probed(user: str, container: str, probe: str, status: Path) -> dict[str, str] | None:
    """What the user's shell has in its environment (`userEnvProbe`); None if it doesn't say.

    The probe has a mark of its own (`probe_mark`), which `stop` ends with the rest of the call on
    an error or a signal, so a startup file that never ends leaves no shell. After PROBE_S, as the
    CLI does after 10 s, it is ended, one line says so, and the command runs without the shell's
    variables. A headless caller (D174) gives it only the seconds it gives Docker, and refuses.
    """
    mark = hashlib.sha256(os.urandom(16)).hexdigest()
    label = f"--env={STATUS_VAR}={probe_mark(status)}"
    argv = ["docker", "exec", "-u", user, label, container, "sh", "-c", PROBE, "sh"]
    limit = HEADLESS_TIMEOUT_S if headless() else PROBE_S
    try:
        done = subprocess.run(
            [*argv, PROBE_FLAGS[probe], mark],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=limit,
        )
    except subprocess.TimeoutExpired as error:
        msg = f"the shell of the devcontainer's user didn't start in {limit}s (a startup file?)"
        if headless():
            raise not_ready(msg, "make down up") from error
        stop(probe_mark(status), signal.SIGKILL)
        note(f"{msg}: the command runs without its variables")
        return {}
    except OSError:  # no docker: `direct` says that it failed
        return None
    found = re.search(
        re.escape(mark.encode()) + b"(.*)" + re.escape(mark.encode()), done.stdout, re.DOTALL
    )
    if done.returncode != 0 or not found:
        return None
    pairs = (item.partition(b"=") for item in found[1].split(b"\0") if item)
    said = {
        k.decode(errors="surrogateescape"): v.decode(errors="surrogateescape") for k, _, v in pairs
    }
    said.pop(STATUS_VAR, None)  # the mark is ours
    return said


class NotDirectError(Exception):
    """A case that `docker exec` can't be made for exactly as the CLI does: its reason."""


def direct(remote: dict[str, str], status: Path) -> Direct | str:
    """The `docker exec` for a command with ``remote`` as --remote-env; else why the CLI has to."""
    try:
        return plan_direct(remote, status)
    except NotDirectError as why:
        return str(why)


def known_container() -> dict[str, Any] | None:
    """The `docker inspect` of this checkout's running dev container, for `direct`.

    What the readiness check found out in this run, else asked: never by a headless caller, whose
    Docker questions have their three seconds (D174), so the CLI then, as before.
    """
    labels = (INSPECTED.get("Config") or {}).get("Labels") or {}
    mine = labels.get("devcontainer.local_folder") == str(ROOT)
    # The one `container_id` finds, which cleanup and a handover use: this folder and this config
    # (a second configuration of it has a container too).
    mine = mine and labels.get("devcontainer.config_file") == str(config_file())
    if INSPECTED and mine:
        running = (INSPECTED.get("State") or {}).get("Status") == "running"
        return INSPECTED if running else None
    if headless():
        return None
    container = container_id("--filter", "status=running")
    inspected = ask("docker", "inspect", container) if container else None
    if inspected is None or inspected.returncode != 0:
        return None
    with contextlib.suppress(ValueError, IndexError):  # not what Docker says: the CLI's
        return dict(json.loads(inspected.stdout)[0])
    return None


def plan_direct(remote: dict[str, str], status: Path) -> Direct:
    """The plan of `direct`. Everything comes from the running container.

    Its metadata label (the merged devcontainer.json and features that built it: remoteUser,
    remoteEnv, userEnvProbe) and its config file, which the label `devcontainer.config_file` names.
    What isn't plain (a variable that is not `containerEnv`, a null, a value that an environment
    file can't hold) is the CLI's: ``NotDirectError``.
    """
    found = known_container()
    if found is None:
        msg = ""  # nothing to say: the CLI's own error will
        raise NotDirectError(msg)
    container = found["Id"]
    try:
        config = found["Config"]
        labels = config.get("Labels") or {}
        entries = json.loads(labels["devcontainer.metadata"])
        settings = jsonc(Path(labels["devcontainer.config_file"]).read_text())
    except (KeyError, IndexError, TypeError, ValueError, OSError) as error:
        msg = f"its configuration can't be read ({type(error).__name__})"
        raise NotDirectError(msg) from error
    entries = entries if isinstance(entries, list) else [entries]
    if not isinstance(settings, dict) or not all(isinstance(entry, dict) for entry in entries):
        msg = "its configuration isn't what is expected"
        raise NotDirectError(msg)
    # The CLI adds the configuration as it is now after the container's metadata, which has no
    # remoteEnv of it if the container was made so (`--omit-config-remote-env-from-metadata`).
    entries = [*entries, {k: settings[k] for k in METADATA_KEYS if k in settings}]
    base = {k: v for k, _, v in (item.partition("=") for item in config.get("Env") or [])}
    local = {"localWorkspaceFolder": str(ROOT), "localWorkspaceFolderBasename": ROOT.name}
    remote_user = next((e["remoteUser"] for e in reversed(entries) if e.get("remoteUser")), None)
    probe = next((e["userEnvProbe"] for e in reversed(entries) if e.get("userEnvProbe")), None)
    probe = probe or "loginInteractiveShell"  # the CLI's own default
    config_env: dict[str, object] = {}
    for entry in entries:
        config_env.update(entry.get("remoteEnv") or {})
    values = {name: substituted(value, base, local) for name, value in config_env.items()}
    user = substituted(remote_user or config.get("User") or "root", base, local)
    folder = substituted(settings.get("workspaceFolder"), base, local)
    if None in values.values() or user is None or folder is None:
        msg = "it has a variable or a workspace folder that only the CLI resolves"
        raise NotDirectError(msg)
    if probe != "none" and probe not in PROBE_FLAGS:
        msg = f"it has the userEnvProbe {probe}"
        raise NotDirectError(msg)
    shell_env = probed(user, container, probe, status) if probe != "none" else {}
    if shell_env is None:
        msg = "its shell didn't say its environment"
        raise NotDirectError(msg)
    # The CLI's order: the shell's, then --remote-env, then the config's remoteEnv.
    wanted = shell_env | remote | {k: v for k, v in values.items() if v is not None}
    extra = {k: v for k, v in wanted.items() if base.get(k) != v}
    # A line ends a value in an environment file: a value with more than one goes in an argument,
    # as the CLI always did (a project's setting, FORWARD_ENV; secrets never come this way).
    inline = {k: v for k, v in extra.items() if re.search(r"[\r\n]", v)}
    if any(not re.fullmatch(r"[^\s=#][^\s=]*", k) or "\0" in v for k, v in extra.items()):
        msg = "a variable's name or value doesn't fit an environment"
        raise NotDirectError(msg)
    tty = ["--tty"] if sys.stdin.isatty() and sys.stdout.isatty() else []
    prefix = ["docker", "exec", "--interactive", *tty, "--user", user, "--workdir", folder]
    return Direct([*prefix, container], {k: v for k, v in extra.items() if k not in inline}, inline)


def run_direct(
    plan: Direct, command: Sequence[str], this: Call, secrets: dict[str, str] | None
) -> int:
    """Run ``command`` with ``plan``.

    The variables go in a file only this user can read, which is gone once the call has ended:
    never in an argument, which every user of the host can see.
    """
    this.via = "docker"
    this.container = plan.prefix[-1]
    handle, name = tempfile.mkstemp(prefix="dev-env-")
    try:
        with os.fdopen(handle, "wb") as written:
            for key, value in plan.env.items():
                written.write(f"{key}={value}\n".encode(errors="surrogateescape"))
        inline = [a for k, v in plan.inline.items() for a in ("--env", f"{k}={v}")]
        prefix = [*plan.prefix[:-1], "--env-file", name, *inline, plan.prefix[-1]]
        this.client = subprocess.Popen([*prefix, *command])
        if secrets:
            hand_over(secrets, this)
        return wait(this.client, "the command to begin", this.status.exists)
    finally:
        with contextlib.suppress(OSError):
            Path(name).unlink()


def hand_over(secrets: dict[str, str], this: Call) -> None:
    """Give the command that ``this`` call is starting its ``secrets``.

    A second `docker exec` takes them on its stdin, a pipe, to `receive` in the container, which
    puts them in its environment and becomes the command. So the value is in no argument (the CLI,
    docker and `ps` show those) and in no variable that Docker is asked to set: for `docker exec
    --env`, containerd writes the process's description, its environment included, to a file on the
    Docker host. The command's own stdin and terminal are left alone.
    """
    container = this.container or container_id()
    if container is None or this.client is None:
        return  # the CLI can't have started anything: it says why
    mark = f"--env={STATUS_VAR}={this.status}"  # `stop` finds it by this, `receive` too
    argv = ["docker", "exec", "--interactive", mark, container, *IN_CONTAINER, "send"]
    pipe = subprocess.PIPE
    data: bytes | None = json.dumps(secrets).encode()
    deadline = time.monotonic() + HANDOVER_S + STOP_KILL_S  # `send` gives up by itself first
    with subprocess.Popen(argv, stdin=pipe, stdout=subprocess.DEVNULL, stderr=pipe) as sender:
        try:
            while True:
                try:
                    _, said = sender.communicate(data, timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    data = None  # it is being written already
                    if this.client.poll() is not None:
                        return  # the command never began: `run` says so
                    if time.monotonic() > deadline:
                        msg = f"the secrets didn't reach the devcontainer in {HANDOVER_S}s"
                        raise DevError(msg) from None
        finally:
            if sender.poll() is None:
                sender.kill()
    if sender.returncode != 0 and this.client.poll() is None:
        why = " ".join(said.decode(errors="replace").split())
        msg = f"the secrets didn't reach the devcontainer: {why}"
        raise DevError(msg)


def meeting_point() -> str:
    """In the devcontainer: where this call's `send` and `receive` meet.

    An abstract socket (unix(7)): no file, and it is gone with the process that opened it. Any
    user in its network can take the name or connect to it, so both ends look at who is there.
    """
    return "\0" + hashlib.sha256(os.environ[STATUS_VAR].encode()).hexdigest()


def check_peer(peer: socket.socket) -> None:
    """Refuse the other end unless it is this container's own, and this user's or root's.

    The kernel says who it is (SO_PEERCRED). The process id is 0 for one that can't be seen from
    here: in another container, which may have the same users and share the network.
    """
    size = struct.calcsize("3i")
    pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size))
    if pid == 0 or uid not in {0, os.getuid()}:
        msg = "another user's process, or another container's, got in between: nothing passed on"
        raise DevError(msg)


def send() -> None:
    """In the devcontainer: pass stdin on to this call's `receive`, once that listens."""
    data = sys.stdin.buffer.read()
    deadline = time.monotonic() + HANDOVER_S
    while True:
        with socket.socket(socket.AF_UNIX) as receiver:
            receiver.settimeout(HANDOVER_S)
            try:
                receiver.connect(meeting_point())
                check_peer(receiver)
                receiver.sendall(data)
            except ConnectionRefusedError:
                if time.monotonic() > deadline:
                    msg = f"the command didn't start in {HANDOVER_S}s"
                    raise DevError(msg) from None
                time.sleep(0.02)
                continue
            except OSError as error:
                raise DevError(str(error)) from None
            return


def receive(command: list[str]) -> None:
    """In the devcontainer: become ``command``, with the secrets from `send` in its environment."""
    # Python's own handling of these would outlive it in the command, or print a traceback.
    for number in (signal.SIGINT, signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(number, signal.SIG_DFL)
    try:
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(meeting_point())
            server.listen(1)
            server.settimeout(HANDOVER_S)
            sender, _ = server.accept()
            with sender, sender.makefile("rb") as stream:
                check_peer(sender)
                sender.settimeout(HANDOVER_S)
                secrets = json.loads(stream.read())
    except (OSError, ValueError) as error:  # ValueError: cut short
        msg = f"{command[0]} wasn't started: its secrets didn't arrive ({error})"
        raise DevError(msg) from None
    try:
        os.execvpe(command[0], command, os.environ | secrets)
    except OSError as error:
        msg = f"can't start {command[0]}: {error.strerror}"
        raise DevError(msg) from None


def stop(status: Path, signum: int, *also: Path) -> None:
    """End what the call ``status`` still runs in the devcontainer, or say that it may run on.

    ``also``: the marks of other processes of the same call (`probe_mark`), ended after it.
    """
    try:
        with within(STOP_LIMIT_S):
            container = container_id()
            if container is None:
                return
            for mark in (status, *also):
                stop_there = [*IN_CONTAINER, "stop", str(mark), str(int(signum))]
                capture("docker", "exec", container, *stop_there)
    except (DevError, OSError) as error:
        why = " ".join(str(error).split())
        with contextlib.suppress(OSError):  # the terminal is gone
            print(
                f"dev.py: the command may still run in the devcontainer ({why}):"
                " `make down` stops it",
                file=sys.stderr,
            )


def stat(pid: int) -> tuple[str, int, int]:
    """In the devcontainer: a process's state, its parent and the time it started."""
    fields = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()
    return fields[0], int(fields[1]), int(fields[19])  # proc_pid_stat(5), from field 3 on


def processes(status: str, known: dict[int, int]) -> dict[int, int]:
    """In the devcontainer: the call's running processes, by id, with the time each started.

    They are those with its mark in their environment, those ``known`` before (a reused id has
    another start time) and all their children: a program can overwrite or clear its environment.
    """
    mark = f"{STATUS_VAR}={status}".encode()
    parents: dict[int, int] = {}
    started: dict[int, int] = {}
    found: set[int] = set()
    for entry in Path("/proc").glob("[0-9]*"):
        pid = int(entry.name)
        with contextlib.suppress(OSError):  # it has ended, or its environment is another user's
            state, parent, start = stat(pid)
            if state == "Z":
                continue
            parents[pid], started[pid] = parent, start
            if known.get(pid) == start or mark in (entry / "environ").read_bytes().split(b"\0"):
                found.add(pid)
    while more := {pid for pid, parent in parents.items() if parent in found} - found:
        found |= more
    return {pid: started[pid] for pid in found}


def stop_here(status: str, signum: int) -> int:
    """In the devcontainer: ask the call's processes to end with ``signum``, wait, then kill.

    Each signal goes through a pidfd whose start time is checked first: never to a reused id.
    """
    with contextlib.suppress(OSError):
        Path(status).unlink(missing_ok=True)
        Path(status).parent.rmdir()  # a command that hasn't begun yet never will (EXIT_STATUS)

    def send(number: int, known: dict[int, int]) -> dict[int, int]:
        targets = processes(status, known)
        for pid, started in targets.items():
            with contextlib.suppress(OSError):  # it has ended, or is another user's: still there
                pidfd = os.pidfd_open(pid)
                try:
                    if stat(pid)[2] == started:
                        signal.pidfd_send_signal(pidfd, number)
                finally:
                    os.close(pidfd)
        return targets

    asked = send(signum, {})
    deadline = time.monotonic() + STOP_GRACE_S
    # Only those asked: what they start to clean up is theirs to wait for.
    while asked.items() & processes(status, asked).items() and time.monotonic() < deadline:
        time.sleep(0.05)
    deadline = time.monotonic() + STOP_KILL_S
    while left := send(signal.SIGKILL, asked):
        if time.monotonic() > deadline:
            print(f"processes {sorted(left)} don't end", file=sys.stderr)
            return 1
        asked |= left
        time.sleep(0.05)
    return 0


def running_container() -> bool:
    """Whether the dev container runs. If Docker failed, which it has said, assume it does."""
    try:
        return bool(container_id("--filter", "status=running"))
    except DevError:
        return True


def run(args: list[str]) -> int:
    """Run a command, after its options (`from_host`), in the devcontainer: its exit code."""
    asked, command = from_host(args)
    if not command:
        msg = "nothing to run"
        raise DevError(msg)
    if in_devcontainer():
        return subprocess.run(command, check=False).returncode
    require_op(asked, command)
    up()
    with call() as this:
        secrets = resolve(asked)
        if any(name not in os.environ for name in asked.references):
            INSPECTED.clear()  # 1Password was asked: the container may be another one by now
        returncode = execute(command, this, names=asked.names, secrets=secrets)
        if this.status.is_file() and (status := this.status.read_text()):
            return int(status)
        began = this.status.is_file()  # else the call was stopped, or the container went, first
        stop(this.status, signal.SIGTERM)  # the CLI was killed or cut off; its command may run on
    cli_failed = returncode != 0 and this.via != "docker"
    if cli_failed and headless():  # most likely npx has no copy; `make up` wouldn't fetch one
        msg = f"{this.via} failed ({returncode})"
        raise not_ready(msg, "make help")
    if returncode != 0:
        if not began and not headless() and not running_container():
            print(GONE_MESSAGE, file=sys.stderr)
        return returncode  # the CLI's own failure: no container, no such command
    msg = f"{command[0]} never reported its exit status: the output of {this.via} was cut short"
    raise DevError(msg)


def down() -> None:
    refresh(validate_idle=False)
    compose_down("--remove-orphans")


def clean() -> None:
    """Remove everything this checkout made in Docker.

    Its compose project (containers, network, its volumes, the images it built) and the images
    the devcontainer CLI layered on them, plus images labelled for this checkout. Shared caches (the
    uv-shared and pnpm-store volumes, the build cache) stay.
    """
    refresh(validate_idle=False)
    images: set[str] = set()
    project = f"label=com.docker.compose.project={project_name()}"
    for cid in capture("docker", "ps", "--all", "--quiet", "--filter", project).split():
        image = json.loads(capture("docker", "inspect", cid))[0]["Config"]["Image"]
        images |= {image, image.removesuffix("-uid")}
    compose_down("--volumes", "--rmi", "local", "--remove-orphans", quiet=True)
    if capture("docker", "ps", "--all", "--quiet", "--filter", project):
        msg = "cannot clean shared environment: containers of this project remain"
        raise DevError(msg)
    old_volumes()
    if ask("docker", "volume", "inspect", UV_SHARED_VOLUME).returncode == 0:
        remove_shared_environment(project_name())
    images.add(f"{project_name()}-dev")
    checkout = f"label={CHECKOUT_LABEL}={ROOT}"
    images |= set(capture("docker", "images", "--quiet", "--filter", checkout).split())
    for name in sorted(images):
        if ask("docker", "image", "inspect", name).returncode != 0:
            continue  # by name or by id: already gone (or never built)
        # Best effort: an image another container still uses stays, and Docker says so.
        rm = ["docker", "image", "rm", name]
        kept = watched(rm, "an image to be removed", stdout=subprocess.DEVNULL)
        print(f"image {name}: {'kept' if kept else 'removed'}", flush=True)


def urls() -> None:
    """Print where each published dev port of this checkout's services is reachable on the host."""
    project = os.environ.get("CHECKOUT_ID", "") if in_devcontainer() else project_name()
    label = f"label=com.docker.compose.project={project}"
    ids = capture("docker", "ps", "--quiet", "--filter", label).split()
    if not ids:
        msg = "the devcontainer is not running: `make up`"
        raise DevError(msg)
    services = json.loads(capture("docker", "inspect", *ids))
    for port, what in DEV_PORTS.items():
        for service in services:
            for binding in (service["NetworkSettings"]["Ports"] or {}).get(f"{port}/tcp") or []:
                print(f"{what}: http://{binding['HostIp'] or '127.0.0.1'}:{binding['HostPort']}")


class Mcp:
    """The bridge between an MCP client, on stdin and stdout, and this checkout's app.

    Opening it starts nothing and asks 1Password nothing: every session does, whether or not it uses
    the app. If the app is up, the client talks with it from the start. If not, the bridge has one
    tool, MCP_TOOL, which starts it, as a call of any other tool does. No answer waits for a slow
    step: it names the step, which goes on, and a later call finds it done.

    The main thread connects (`within` needs it). One thread reads the client, one the app, and each
    request has its own; ``changed`` guards what they share, stdout included. No host port is used,
    so parallel checkouts never reach each other.
    """

    def __init__(self) -> None:
        self.out = os.fdopen(os.dup(1), "w")
        os.dup2(2, 1)  # what a step or its programs print is no part of the protocol: to stderr
        self.changed = threading.Condition()
        self.hello: dict[str, Any] = {}  # what the client's `initialize` said, and whether it has
        self.greeted = False  # an answer
        self.wanted: queue.SimpleQueue[bool] = queue.SimpleQueue()  # a connection; True: start it
        self.step = ""  # what connecting waits for; none: it isn't under way
        self.since = 0.0  # when it began
        self.starting = False  # a start is under way, or has failed and no call has told it yet
        self.failure = ""  # of the last try
        self.relay: subprocess.Popen[str] | None = None  # the connection
        self.welcome: dict[str, Any] = {}  # the app's answer to ``hello``
        self.unanswered: set[int | str] = set()  # the requests that the app has

    def serve(self) -> None:
        """Until the client closes stdin or a signal comes: then nothing of it runs on."""
        with contextlib.suppress(PermissionError):  # a session's leader has a group of its own
            os.setpgrp()
        for number in STOP_SIGNALS:
            signal.signal(number, interrupted)
        threading.Thread(target=self.listen, daemon=True).start()
        try:
            while True:
                self.connect(start=self.wanted.get())
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            os.killpg(0, signal.SIGTERM)

    def listen(self) -> None:
        try:
            for line in sys.stdin.buffer:
                message = json.loads(line)
                if "id" in message and "method" in message:
                    threading.Thread(target=self.answer, args=(message,), daemon=True).start()
                elif message.get("method") != "notifications/initialized":  # `relay` sends its own
                    self.pass_on(message)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    def say(self, message: dict[str, Any]) -> None:
        with self.changed, contextlib.suppress(OSError):  # the client is gone: `listen` hears it
            print(json.dumps({"jsonrpc": "2.0"} | message), file=self.out, flush=True)

    def answer(self, message: dict[str, Any]) -> None:
        """Answer one of the client's requests, or have the app do it."""
        number, method, params = message["id"], message["method"], message.get("params") or {}
        if method == "initialize":
            with self.changed:
                self.hello = params
                self.say({"id": number, "result": self.greet()})
                self.greeted = True
            return
        if method == "tools/call":
            why = self.connected()
            if why or params.get("name") == MCP_TOOL["name"]:
                said = why or (
                    "Connected: this server's list has the app's own tools now. The app runs on"
                    " after this session: `make down` stops it. If the tools aren't in your list,"
                    " this server has to be reconnected.\n\n" + self.welcome.get("instructions", "")
                )
                content = [{"type": "text", "text": said}]
                self.say({"id": number, "result": {"content": content, "isError": bool(why)}})
                return
        with self.changed:
            if self.relay:
                self.unanswered.add(number)
                self.pass_on(message)
            elif method == "tools/list":
                self.say({"id": number, "result": {"tools": [MCP_TOOL]}})
            elif method == "ping":
                self.say({"id": number, "result": {}})
            else:  # `server/discover` too: a client that tries it goes on with `initialize`
                self.refuse(number, f"no {method}: the app isn't connected", -32601)

    def refuse(self, number: int | str, why: str, code: int = -32000) -> None:
        self.say({"id": number, "error": {"code": code, "message": f"dev.py: {why}"}})

    def greet(self) -> dict[str, Any]:
        """The app's answer to `initialize` if it is up, else one in its place."""
        self.begin(start=False)
        self.changed.wait_for(lambda: not self.step, MCP_ANSWER_S)
        if self.relay:
            return self.welcome
        return {
            "protocolVersion": self.hello["protocolVersion"],
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": {"name": project_name(), "version": "0"},
            "instructions": (
                "This project's app isn't connected, so its tools are missing here. When you need"
                f" them, call `{MCP_TOOL['name']}`: it starts the app, in minutes the first time."
            ),
        }

    def begin(self, *, start: bool) -> None:
        self.step, self.starting, self.since = "the connection", start, time.monotonic()
        self.wanted.put(start)

    def connected(self) -> str:
        """Connect, starting the app if it isn't up: "" once it is done, or why it isn't (yet)."""
        deadline = time.monotonic() + MCP_ANSWER_S
        with self.changed:
            # `greet`'s look first; then a start, unless one is under way or its failure is untold.
            self.changed.wait_for(lambda: self.starting or not self.step, MCP_ANSWER_S)
            if not (self.step or self.relay or self.starting):
                self.begin(start=True)
            self.changed.wait_for(lambda: not self.step, deadline - time.monotonic())
            if self.step:
                then = "Call this again in a minute"
                if time.monotonic() - self.since > MCP_LIMIT_S:
                    then = "It takes long: tell the user, who can look, and call this again later"
                return f"Not yet: waiting for {self.step}. {then}."
            self.starting = False  # told; another call that waited for it hears it too
            why = f"Not connected: {self.failure}. The next call tries again."
            return "" if self.relay else why

    def pass_on(self, message: dict[str, Any]) -> None:
        with self.changed, contextlib.suppress(OSError):  # the app is gone: `hear` hears it
            if self.relay:
                print(json.dumps(message), file=self.relay.stdin, flush=True)

    def hear(self, relay: subprocess.Popen[str]) -> None:
        """Pass on what the app says, until the connection ends."""
        with contextlib.suppress(ValueError):  # it can end in the middle of a line
            for line in relay.stdout or ():
                message = json.loads(line)
                with self.changed:
                    if "method" not in message:
                        self.unanswered.discard(message["id"])
                    self.say(message)
        relay.kill()
        with self.changed:
            self.set_relay(None)
            for number in self.unanswered:
                self.refuse(number, "the app's connection ended: the next tool call connects again")
            self.unanswered.clear()

    def set_relay(self, relay: subprocess.Popen[str] | None) -> None:
        self.relay = relay
        if self.greeted:
            self.say({"method": "notifications/tools/list_changed"})

    def connect(self, *, start: bool) -> None:
        """In the main thread: connect to the app if it is up, or can be started; else say why."""
        relay, why = None, ""
        running = ("--filter", "status=running")
        try:
            name, token = self.token(start=start)
            self.step = "Docker to list the containers (does `docker ps` answer?)"
            if container := container_id(*running):
                self.step = f"the app to answer (see {MCP_LOG} in the devcontainer)"
                relay = self.attach(container, name, token, start=False)
            if start and not relay:
                self.step = "the devcontainer to start (the first time it builds an image: minutes)"
                up()
                self.step = f"the app's server to start (see {MCP_LOG} in the devcontainer)"
                relay = self.attach(container_id(*running) or "", name, token, start=True)
        except (DevError, OSError, ValueError) as error:
            why = " ".join(str(error).split())
        with self.changed:
            self.step, self.failure = "", why or "the connection ended at once"
            self.starting = start and not relay
            if relay:
                self.set_relay(relay)
                threading.Thread(target=self.hear, args=(relay,), daemon=True).start()
            self.changed.notify_all()

    def token(self, *, start: bool) -> tuple[str, str]:
        """The app's Bearer token after its name in project.mk (SECRETS_FOR_mcp), if it has one."""
        lines = capture("make", "--no-print-directory", "mcp-options").splitlines()
        asked, _ = from_host([line for line in lines if line.startswith("--secret=")])
        name = " ".join(asked.references)
        if not name:
            return "", ""
        if start:
            self.step = f"1Password to give {name} (unlock its app and approve its prompt)"
            require_op(asked, ("make", "up"))
        elif not os.environ.get(name):
            msg = f"1Password isn't asked for {name} before somebody wants the app"
            raise DevError(msg)
        token = " ".join(resolve(asked).values())
        if not re.fullmatch(r"[!-~]+", token):  # http.client's own error would show it
            msg = f"{name} (SECRETS_FOR_mcp) can't be a Bearer token: that is one word, in ASCII"
            raise DevError(msg)
        return name, token

    def attach(
        self, container: str, name: str, token: str, *, start: bool
    ) -> subprocess.Popen[str] | None:
        """Connect to the app through `relay`, whose stdin gets the token: no argument has it."""
        argv = ["docker", "exec", "--interactive", container, *IN_CONTAINER, "relay"]
        pipe = subprocess.PIPE
        relay = subprocess.Popen(argv, stdin=pipe, stdout=pipe, text=True)
        told = {"start": start, "name": name, "token": token, "hello": self.hello}
        print(json.dumps(told), file=relay.stdin, flush=True)
        said: dict[str, Any] = {"method": ""}
        while "method" in said:  # a notification before the answer
            said = json.loads((relay.stdout and relay.stdout.readline()) or "{}")
        if said.get("result"):
            self.welcome = said["result"]
            return relay
        relay.kill()  # its end in the devcontainer stops when its stdin does
        if "result" in said:
            return None
        why = said.get("error", {}).get("message")
        raise DevError(why or "the connection into the devcontainer was cut")


def app_answers() -> bool | None:
    """In the devcontainer: whether the app's dev server is healthy. None: nobody listens."""
    app = http.client.HTTPConnection("127.0.0.1", APP_PORT, timeout=2)
    with contextlib.suppress(OSError, http.client.HTTPException), contextlib.closing(app):
        try:
            app.connect()
        except ConnectionRefusedError:
            return None
        app.request("GET", "/healthz")
        return app.getresponse().status == http.HTTPStatus.OK
    return False


def await_app(*, start: bool) -> bool:
    """In the devcontainer: wait until the app is healthy. False: nobody listens, nor may it start.

    A server that listens is waited for, however slow. One that was started here has the log's lock
    for as long as it runs, so no second one starts beside it. A failed start leaves none.
    """
    server, deadline = None, time.monotonic() + MCP_LIMIT_S
    while not (healthy := app_answers()):
        if healthy is None and not start:
            return False
        if healthy is None and not server:
            with contextlib.suppress(BlockingIOError), Path(MCP_LOG).open("ab") as log:
                fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
                log.truncate(0)
                server = subprocess.Popen(
                    ["make", "serve"],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    cwd=ROOT,
                    start_new_session=True,
                )
        # `attach` sends no more before it has an answer: what can be read is the end of stdin.
        gone = select.select([sys.stdin], [], [], 0.5)[0]
        ended = server and server.poll() is not None
        if gone or ended or time.monotonic() > deadline:
            if server:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(server.pid, signal.SIGKILL)
            why = "`make serve` ended" if ended else f"the app isn't healthy in {MCP_LIMIT_S}s"
            msg = f"{why}: see {MCP_LOG} in the devcontainer"
            raise DevError(msg)
    return True


relay_says = threading.Lock()


def relay_say(message: dict[str, Any]) -> None:
    with relay_says:
        print(json.dumps(message), flush=True)


def exchange(message: dict[str, Any], headers: dict[str, str], name: str) -> None:
    """In the devcontainer: POST ``message`` to the app and print what it answers, or an error.

    http.client, as it uses no proxy and follows no redirect: a token goes to this port alone.
    """
    method = message.get("method")
    limit_s = None if method == "tools/call" else MCP_ANSWER_S
    app = http.client.HTTPConnection("127.0.0.1", APP_PORT, limit_s)
    why = "the app's answer was cut short"
    try:
        app.request("POST", "/mcp", json.dumps(message), headers)
        for said in said_by_app(app.getresponse(), headers, name):
            if method == "initialize" and "result" in said:
                headers["MCP-Protocol-Version"] = said["result"]["protocolVersion"]
            relay_say(said)
            if "method" not in said:
                return
    except TimeoutError:
        why = f"the app gave no answer in {limit_s}s"
    except OSError:  # it has stopped: `hear` says so for every request
        os._exit(1)
    except (DevError, ValueError, http.client.HTTPException) as error:
        why = str(error)
    if "id" in message and method:
        error = {"code": -32000, "message": f"{why}: see {MCP_LOG} in the devcontainer"}
        relay_say({"jsonrpc": "2.0", "id": message["id"], "error": error})


def said_by_app(
    reply: http.client.HTTPResponse, headers: dict[str, str], name: str
) -> Generator[dict[str, Any]]:
    if reply.status in {401, 403}:
        refused = f"the app refused the token in {name}"
        wanted = "the app wants a token and project.mk names none (SECRETS_FOR_mcp)"
        msg = f"{refused if name else wanted}, HTTP {reply.status}"
        raise DevError(msg)
    if reply.status >= http.HTTPStatus.MULTIPLE_CHOICES:
        msg = f"the app answered HTTP {reply.status}"
        raise DevError(msg)
    if session := reply.getheader("Mcp-Session-Id"):
        headers["Mcp-Session-Id"] = session
    if reply.getheader("Content-Type", "").startswith("text/event-stream"):
        lines = (line[5:] for line in reply if line.startswith(b"data:"))
    else:
        lines = iter([reply.read()])
    yield from (json.loads(line) for line in lines if line.strip())


def relay() -> None:
    """In the devcontainer: `attach`'s end of the connection. It ends with its stdin.

    The first line says whether to start the app, and has the token and what the client said to
    `initialize`: the first answer is the app's to that, or null if it isn't up. The other lines are
    the client's messages.
    """
    told = json.loads(sys.stdin.readline())
    if Path(IDLE_MARKER).exists():
        relay_say({"error": {"message": IDLE_MESSAGE}})
        return
    try:
        if not await_app(start=told["start"]):
            relay_say({"result": None})
            return
    except (DevError, OSError) as error:  # OSError: the log is another user's
        relay_say({"error": {"message": str(error)}})
        return
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if told["token"]:
        headers["Authorization"] = f"Bearer {told['token']}"
    hello = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": told["hello"]}
    exchange(hello, headers, told["name"])
    exchange({"jsonrpc": "2.0", "method": "notifications/initialized"}, headers, told["name"])
    for line in sys.stdin:
        message = json.loads(line)
        given = (message, headers, told["name"])
        if "id" in message:
            threading.Thread(target=exchange, args=given, daemon=True).start()
        else:  # in order, before what follows
            exchange(*given)
    os._exit(0)  # not waiting for the app's answers: nobody does


def devkit_ref() -> str:
    """The devkit-core commit the dev image installs, proven to be its release tag's.

    GitHub serves a fork's commits through the upstream URL, so a commit alone proves nothing; a
    tag is devkit-core's own. Everything that runs devkit-core calls this first. It fails closed:
    a pin is trusted only once devkit-core has confirmed it, which is then remembered.
    """
    text = (ROOT / ".devcontainer" / "Dockerfile").read_text()
    found = DEVKIT_PIN.search(text)
    code = re.sub(r"^\s*#.*", "", text, flags=re.MULTILINE)
    # Counted in the letters alone, as Docker joins a name split by `\` or quotes.
    uses = re.sub(r"\W", "", code).count("DEVKIT_CORE_REF")
    if found is None or DEVKIT_INSTALL not in code or uses != DEVKIT_USES:
        msg = (
            ".devcontainer/Dockerfile must have DEVKIT_CORE_REF in two places only:"
            " `ARG DEVKIT_CORE_REF=<commit>`, right below its renovate comment with"
            f" `version=<tag>`, and the install line's `{DEVKIT_INSTALL}`: undo the change to it"
        )
        raise DevError(msg)
    tag, sha = found.groups()
    entry, cache = f"{DEVKIT_CORE} {tag} {sha}", devkit_cache()
    with contextlib.suppress(OSError):  # no cache yet, or unreadable: ask
        if cache and entry in cache.read_text(errors="replace").splitlines():
            return sha
    actual = devkit_tag(tag)
    if actual != sha:
        msg = (
            f".devcontainer/Dockerfile pins devkit-core {tag} at {sha}, but {DEVKIT_CORE} has"
            f" {f'that tag at {actual}' if actual else 'no such tag'}: undo the change to the pin"
        )
        raise DevError(msg)
    with contextlib.suppress(OSError):  # can't be remembered: asked again next time
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            with cache.open("a") as file:
                file.write(f"{entry}\n")
    return sha


def devkit_cache() -> Path | None:
    """Where proven pins are remembered; None if that, or the home, is in the checkout."""
    with contextlib.suppress(RuntimeError):
        path = Path.home().absolute() / DEVKIT_VERIFIED
        inside = any(p.is_relative_to(ROOT.resolve()) for p in (path, path.resolve()))
        return None if inside else path
    return None


def devkit_tag(tag: str) -> str | None:
    """The commit ``tag`` points to in devkit-core itself, or None if it has no such tag.

    Run outside the checkout, whose own git config could send the URL elsewhere.
    """
    if headless():  # the network can take DEVKIT_TIMEOUT_S
        msg = f"devkit-core {tag} isn't verified on this machine yet"
        raise not_ready(msg)
    ref = f"refs/tags/{tag}"
    peeled = ref + "^{}"  # an annotated tag's commit; a lightweight tag is one itself
    print(f"dev.py: checking devkit-core {tag} at {DEVKIT_CORE} (once per pin)", file=sys.stderr)
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV} | GIT_NO_PROMPT
    if devkit_cache() is None:  # the home is the checkout's, and so is its .gitconfig
        env["GIT_CONFIG_GLOBAL"] = os.devnull
    try:
        with subprocess.Popen(
            ["git", "-c", "credential.helper=", "ls-remote", DEVKIT_CORE, ref, peeled],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            cwd=ROOT.anchor,
            env=env,
            start_new_session=True,  # no terminal for ssh to ask on
        ) as process:
            try:
                stdout, stderr = process.communicate(timeout=DEVKIT_TIMEOUT_S)
            except BaseException:  # a timeout or Ctrl-C: git's http helper would outlive git
                os.killpg(process.pid, signal.SIGKILL)
                raise
        why = f"git exited {process.returncode}: {' '.join(stderr.split())}"
        if process.returncode == 0:
            answer = [re.fullmatch(r"([0-9a-f]{40})\t(\S+)", s) for s in stdout.splitlines()]
            commits = {found[2]: found[1] for found in answer if found}
            if len(commits) == len(answer):  # every line is a ref, each named once
                return commits.get(peeled) or commits.get(ref)
            why = "its answer is not a list of refs"
    except subprocess.TimeoutExpired:
        why = f"no answer in {DEVKIT_TIMEOUT_S}s"
    except OSError as error:
        why = str(error)
    msg = f"cannot verify devkit-core {tag} at {DEVKIT_CORE}: {why}; run once online"
    raise DevError(msg)


def undeclared_rulesets() -> dict[str, str]:
    """The repo's own live rulesets that no file in .github/rulesets/ declares: name -> API path."""
    folder = ROOT / ".github" / "rulesets"
    if not folder.is_dir():
        return {}  # `dk` deletes none then
    declared = {json.loads(path.read_text())["name"] for path in folder.glob("*.json")}
    repo = capture("gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    path = f"repos/{repo}/rulesets"
    live = json.loads(capture("gh", "api", f"{path}?includes_parents=false&per_page=100"))
    return {one["name"]: f"{path}/{one['id']}" for one in live if one["name"] not in declared}


def keep_rulesets(args: list[str]) -> list[str]:
    """``args`` for `dk repo apply`, once each ruleset it would delete is one it was told to.

    A repo may have rules that the template knows nothing of, such as who creates its release tags,
    and GitHub keeps no copy of a deleted one. So an apply that would delete one stops before it
    changes anything, unless `--delete-ruleset <name>` names it; then its JSON is printed first.
    """
    told, options = args[3::2], args[2::2]
    if args[:2] != ["repo", "apply"] or any(option != DELETE_RULESET for option in options):
        msg = f"`dk repo apply` takes only {DELETE_RULESET} <name> here, not: {' '.join(args)}"
        raise DevError(msg)
    if len(told) != len(options):
        msg = f"{DELETE_RULESET} needs a name"
        raise DevError(msg)
    undeclared = undeclared_rulesets()
    if wrong := [name for name in told if name not in undeclared]:
        msg = f"{DELETE_RULESET}: no undeclared ruleset {', '.join(map(repr, wrong))} on GitHub"
        raise DevError(msg)
    if unasked := sorted(undeclared.keys() - OWN_RULESETS - set(told)):
        msg = (
            "nothing applied: GitHub has rulesets that no file in .github/rulesets/ declares, and"
            f" this would delete them: {', '.join(map(repr, unasked))}. Declare each in a file"
            " there, with its bypass_actors, or name it to delete it:"
            f" ARGS=\"{DELETE_RULESET} '<name>'\""
        )
        raise DevError(msg)
    for name in sorted(undeclared):
        note(f"deleting the ruleset {name!r}, which was: {capture('gh', 'api', undeclared[name])}")
    return args[:2]


def immutable_releases_off() -> str | None:
    """The API path of the immutable releases that repo-settings.json wants, while they are off.

    `dk` does not know the setting. It is never turned off from here.
    """
    settings = ROOT / ".github" / "repo-settings.json"
    if not settings.is_file() or not json.loads(settings.read_text()).get("immutable_releases"):
        return None
    repo = capture("gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    path = f"repos/{repo}/immutable-releases"
    return None if json.loads(capture("gh", "api", path))["enabled"] else path


def host_dk(args: list[str]) -> None:
    """Run `dk` on the host through uvx, at the dev image's pin (cached after the first run)."""
    if not shutil.which("uvx"):
        msg = "needs uv (uvx) on the host"
        raise DevError(msg)
    source = f"git+{DEVKIT_CORE}@{devkit_ref()}#subdirectory=python"
    if {"repo", "apply"} <= set(args):
        args = keep_rulesets(args)
        if setting := immutable_releases_off():
            capture("gh", "api", "--method", "PUT", setting)
            note("immutable releases: turned on, for what is released from now on")
    command = ["uvx", "--from", source, "--python", "3.14", "dk", *args]
    # with an option, `check` is CI's: its token may not read this setting
    if args == ["repo", "check"] and immutable_releases_off():
        subprocess.run(command, cwd=ROOT, check=False)
        msg = "immutable releases: want on, live off (`make repo-apply` turns them on)"
        raise DevError(msg)
    os.execvp("uvx", command)


def bootstrap_command(options: Sequence[str]) -> str:
    if len(options) == 1 and options[0] in {"--local", "--public"}:
        return f"make bootstrap-{options[0][2:]}"
    return "make bootstrap" + (f' ARGS="{" ".join(options)}"' if options else "")


def step(options: Sequence[str], what: str, *argv: str) -> None:
    """A step of `bootstrap` with ``options``, on the host: say it, run it, stop on failure."""
    print(f"bootstrap: {what}", file=sys.stderr)
    process = subprocess.Popen(argv, cwd=ROOT)
    try:
        code = process.wait()
    except Interrupted:
        end(process, signal.SIGTERM)  # a git hook in it is a dev.py too, which stops its checks
        raise
    if code != 0:
        again = bootstrap_command(options)
        msg = f"{what} failed: fix it and run `{again}` again (done steps are skipped)"
        raise DevError(msg)


def answer(name: str) -> str:
    """A top-level answer from .copier-answers.yml (a plain `key: value` line; stdlib only)."""
    text = (ROOT / ".copier-answers.yml").read_text()
    found = re.search(rf"^{re.escape(name)}: *(.+)$", text, re.MULTILINE)
    if found is None:
        msg = f".copier-answers.yml has no {name}"
        raise DevError(msg)
    return found.group(1).strip().strip("'\"")


# A filter pattern or event name bootstrap reads: plain, or quoted with no escapes. Anything else
# (an anchor, an alias, a tag, a flow mapping, a comma or space inside quotes) is refused.
YAML_ITEM = re.compile(r"""'([\w./*!?+\[\]-]*)'|"([\w./*!?+\[\]-]*)"|([\w./-][\w./*!?+-]*)""")


def yaml_items(value: str) -> list[str]:
    """A plain YAML scalar or flow list (`[a, 'b']`) as strings; empty when the list follows.

    Strict: every item must be a plain or simply quoted pattern (YAML_ITEM). Any other shape is
    refused rather than read, since a misread filter would drop a workflow.
    """
    value = re.sub(r"(^|\s+)#.*$", "", value).strip()  # `branches: # why` has no space before #
    if value in {"", "{}"}:
        return []  # the list follows, or `workflow_dispatch: {}` (an event with no filters)
    body = value[1:-1] if value.startswith("[") and value.endswith("]") else value
    items = [item.strip() for item in body.split(",")]
    if body == value and len(items) > 1:
        items = [value]  # a plain scalar's comma is part of it: refused below
    found = [YAML_ITEM.fullmatch(item) for item in items if item]
    if not all(found):
        msg = f"bootstrap can't read `{value}` in `on:` (only plain or simply quoted patterns)"
        raise DevError(msg)
    return [next(g for g in m.groups() if g is not None) for m in found if m]


def yaml_scalar(value: str) -> str:
    """A plain or simply quoted YAML scalar, without a trailing comment.

    A quoted one with an escape or a quote inside it is refused rather than misread.
    """
    if value[:1] in {"'", '"'}:
        if not (quoted := re.fullmatch(r"""(['"])([^'"\\]*)\1\s*(#.*)?""", value)):
            msg = f"bootstrap can't read `{value}` (a quoted name with a quote or escape in it)"
            raise DevError(msg)
        return quoted.group(2)
    return re.sub(r"\s+#.*$", "", value).strip()


def runs_on_main(push: dict[str, list[str]], files: Sequence[str]) -> bool:
    """Does a `push:` trigger with these filters start for a push of ``files`` to main?

    ``files`` are those the push changes: on the first commit, every file. A tag filter alone never
    matches a branch.
    """
    if "paths" in push and not any(taken(f, push["paths"]) for f in files):
        return False
    if "paths-ignore" in push and all(taken(f, push["paths-ignore"]) for f in files):
        return False
    branches, ignored = push.get("branches"), push.get("branches-ignore")
    if branches is None and ignored is None:
        return not {"tags", "tags-ignore"} & set(push)
    if branches is not None:
        return matches_main(branches)
    return not any(fnmatch.fnmatchcase("main", readable(b)) for b in ignored or [])


def matches_main(branches: list[str]) -> bool:
    """Does a `branches:` list take main? GitHub reads it in order.

    The last pattern that matches decides: a `!pattern` excludes until a later one includes again.
    """
    hit = False
    for pattern in branches:
        negated = pattern.startswith("!")
        if fnmatch.fnmatchcase("main", readable(pattern.removeprefix("!"))):
            hit = not negated
    return hit


def taken(path: str, patterns: list[str]) -> bool:
    """Does a `paths:` list take ``path``? In order, as for branches, with GitHub's glob."""
    hit = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        if filter_glob(pattern.removeprefix("!")).fullmatch(path):
            hit = not negated
    return hit


def readable(pattern: str) -> str:
    """``pattern``, unless it uses a filter character bootstrap does not read: `+`, `?`, `[...]`.

    GitHub reads `+` and `?` as "one or more" and "zero or one" of the character before them, not as
    the globs fnmatch knows. Misread, a pattern would drop a workflow the push starts.
    """
    if any(c in pattern for c in "+?[]"):
        msg = (
            f"bootstrap can't read `{pattern}` in `on:` (a filter pattern with `+`, `?` or `[...]`)"
        )
        raise DevError(msg)
    return pattern


def filter_glob(pattern: str) -> re.Pattern[str]:
    """GitHub's filter glob: `*` stays within a directory, `**` crosses them."""
    out = ""
    for token in re.findall(r"\*\*/|\*\*|\*|[^*]+", readable(pattern)):
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}.get(token, re.escape(token))
    return re.compile(out)


def push_trigger(text: str) -> tuple[str, bool, dict[str, list[str]]]:
    """A workflow file's `name:`, whether its `on:` has `push`, and that trigger's filters.

    The name is empty when the file has none; the filters are keyed as in YAML (`branches`, ...).
    Keys may be quoted (`"on":`) and events listed (`- push`). A top-level or event line it does
    not read, a flow mapping, a multi-line flow list or any other line under `push:` it does not
    read is refused rather than misread.
    """
    name, block, on_value, on_lines = "", "", "", list[str]()
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or line.rstrip() in {"---", "..."}:
            continue
        if line[0].isspace():
            on_lines += [line] if block == "on" else []
            continue
        if not (top := re.match(r"""^(["']?)([\w-]+)\1\s*:\s*(.*?)\s*$""", line)):
            msg = f"bootstrap can't read `{line.strip()}` at the top level"
            raise DevError(msg)
        block, value = top.group(2), top.group(3)
        name = yaml_scalar(value) if block == "name" and value else name
        on_value = value if block == "on" else on_value
    return name, *on_trigger(on_value, on_lines)


def on_trigger(value: str, lines: list[str]) -> tuple[bool, dict[str, list[str]]]:
    """Whether an `on:` (its inline value, then its lines) has `push`, and that push's filters."""
    pushes, trigger, key = "push" in yaml_items(value), "", ""
    push = dict[str, list[str]]()
    indent = len(lines[0]) - len(lines[0].lstrip()) if lines else 0
    for line in lines:
        if len(line) - len(line.lstrip()) == indent:
            trigger, key = on_event(line), ""
            pushes |= trigger == "push"
        elif trigger == "push":
            key = push_filter_line(line, key, push)
    return pushes, push


def on_event(line: str) -> str:
    """The event an `on:` line names: `push:` (`push :` too) or a listed `- push`."""
    if event := re.match(r"""\s*(["']?)([\w-]+)\1\s*:(.*)$""", line):
        if event.group(2) == "push":  # `push: {branches: [x]}` is refused, not read as no filter
            yaml_items(event.group(3))
        return event.group(2)
    if listed := re.match(r"\s*-\s*(.+)$", line):
        return "push" if "push" in yaml_items(listed.group(1)) else "listed"
    msg = f"bootstrap can't read `{line.strip()}` in `on:`"
    raise DevError(msg)


def push_filter_line(line: str, key: str, push: dict[str, list[str]]) -> str:
    """Read one line under `push:` into ``push``; the filter key it belongs to.

    A key (`branches: [main]`) or an item of the key before it (`- main`); any other line, such as
    `branches:` then `[main]` below it, is refused rather than dropped.
    """
    if field := re.match(r"\s*([\w-]+)\s*:\s*(.*)$", line):
        push[field.group(1)] = yaml_items(field.group(2))
        return field.group(1)
    if key and (item := re.match(r"\s*-\s*(.+)$", line)):
        push[key] += yaml_items(item.group(1))
        return key
    msg = f"bootstrap can't read `{line.strip()}` in `on: push:`"
    raise DevError(msg)


def push_workflows(files: Sequence[str]) -> collections.Counter[str]:
    """The names of the workflows a push of ``files`` to main starts, as `gh run list` names them.

    Read from `.github/workflows/*.yml` with the stdlib (the rendered files are plain YAML in one
    layout). A workflow without `name:` is named by its path, as GitHub does. Counted, so two
    workflows that share a name expect two runs.
    """
    names = collections.Counter[str]()
    for path in sorted((ROOT / ".github" / "workflows").glob("*.y*ml")):
        try:
            name, pushes, push = push_trigger(path.read_text())
            if pushes and runs_on_main(push, files):
                names[name or f".github/workflows/{path.name}"] += 1
        except DevError as e:
            msg = f"{path.relative_to(ROOT)}: {e}"
            raise DevError(msg) from e
    return names


def gh_text(*argv: str) -> str:
    """A `gh` command's output, riding out a few failures in a row (a network or API blip)."""
    for attempt in range(1, CI_GH_TRIES + 1):
        try:
            return capture(*argv)
        except DevError:
            if attempt == CI_GH_TRIES:
                raise
            time.sleep(CI_POLL_S)
    return ""  # unreachable: the last attempt returns or raises


def gh_json(*argv: str) -> Any:  # ruff: ignore[any-type] gh's JSON, read by key
    """`gh ... --json` parsed, riding out a few failures in a row (empty or cut-off output too)."""
    for attempt in range(1, CI_GH_TRIES + 1):
        text = gh_text(*argv)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            if attempt == CI_GH_TRIES:
                msg = f"`{' '.join(argv)}` did not print JSON: {text[:200]!r}"
                raise DevError(msg) from None
            time.sleep(CI_POLL_S)
    return None  # unreachable: the last attempt returns or raises


def failed_log(run_id: str) -> str:
    """A run's `--log-failed`, or empty (said on stderr) when GitHub still will not serve it."""
    try:
        return gh_text("gh", "run", "view", run_id, "--log-failed")
    except DevError as e:
        print(f"bootstrap: could not read the failed log of run {run_id}: {e}", file=sys.stderr)
        return ""


def listed_runs(sha: str) -> dict[str, dict[str, Any]]:
    """The workflow runs GitHub has started on ``sha``, by id: status, conclusion, attempt, url."""
    fields = "databaseId,workflowName,headSha,status,conclusion,url,attempt,event"
    limit = str(CI_LIST_LIMIT + 1)  # gh lists 20 runs unless told otherwise
    runs = gh_json("gh", "run", "list", "--commit", sha, "--json", fields, "--limit", limit) or []
    if len(runs) > CI_LIST_LIMIT:
        msg = f"{len(runs)} CI runs on {sha[:12]}: more than bootstrap reads ({CI_LIST_LIMIT})"
        raise DevError(msg)
    return {str(r["databaseId"]): r for r in runs if r.get("headSha", sha) == sha}


def ci_runs(sha: str, expected: collections.Counter[str]) -> set[str]:
    """The ids of the runs on ``sha``, once GitHub has started one for each expected workflow."""
    deadline = time.monotonic() + CI_APPEAR_TIMEOUT_S
    while True:
        runs = listed_runs(sha)
        pushed = collections.Counter(
            r["workflowName"] for r in runs.values() if r["event"] == "push"
        )
        missing = expected - pushed  # a dispatched run of `core` does not stand in for the push's
        if runs and not missing:
            return set(runs)
        if time.monotonic() > deadline:
            what = ", ".join(sorted(missing)) if missing else "any workflow"
            msg = f"no CI run started for {sha[:12]} within {CI_APPEAR_TIMEOUT_S}s: {what}"
            raise DevError(msg)
        time.sleep(CI_POLL_S)


def finished(
    sha: str, run_ids: set[str], attempts: dict[str, int] | None = None
) -> dict[str, dict[str, Any]]:
    """Wait until every run on ``sha`` has completed, then each one's state with its jobs, by id.

    One `gh run list` a poll (not one call a run: the API's rate limit); a run that starts while
    waiting is waited for too; one still going at the deadline fails. For a rerun, ``attempts``
    holds each run's attempt before it: that attempt is not the result.
    """
    deadline = time.monotonic() + CI_FINISH_TIMEOUT_S
    past = attempts or {}
    while True:
        runs = listed_runs(sha)
        run_ids |= set(runs)
        going = [
            runs.get(i, {"workflowName": i, "url": "(not listed)"})
            for i in sorted(run_ids)
            if i not in runs
            or runs[i]["status"] != "completed"
            or runs[i].get("attempt", 1) <= past.get(i, 0)
        ]
        if not going:
            fields = "databaseId,workflowName,headSha,status,conclusion,url,attempt,jobs"
            return {i: gh_json("gh", "run", "view", i, "--json", fields) for i in sorted(run_ids)}
        if time.monotonic() > deadline:
            names = ", ".join(f"{s['workflowName']} {s['url']}" for s in going)
            msg = f"CI did not finish within {CI_FINISH_TIMEOUT_S}s: {names}"
            raise DevError(msg)
        time.sleep(CI_POLL_S)


def red_jobs(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [j for j in state.get("jobs") or [] if j.get("conclusion") not in CI_GREEN]


def cache_denied(run_id: str, state: dict[str, Any]) -> bool:
    """Did this run's first attempt fail only because ghcr denied its image-cache push?"""
    red = red_jobs(state)
    if state.get("attempt", 1) != 1 or not red:
        return False  # once per run, across resumed bootstraps too
    if not all(
        j.get("name", "").endswith(CI_RETRY_JOB) and j.get("conclusion") == "failure" for j in red
    ):
        return False
    log = failed_log(run_id)  # no log, no proof of a denial: the failure stands
    return bool(CI_PUSH_DENIED.search(log)) and not CI_BUILD_FAILED.search(log)


def warning(run_id: str, state: dict[str, Any]) -> str | None:
    """Why this run's failure is only a warning, or None when it is a failure."""
    if state["workflowName"] not in CI_WARN_ONLY:
        return None
    jobs, proof, why = CI_WARN_ONLY[state["workflowName"]]
    red = red_jobs(state)
    if state["conclusion"] != "failure" or not red:
        return None
    if not all(j.get("conclusion") == "failure" and j.get("name", "") in jobs for j in red):
        return None
    log = failed_log(run_id)  # no log, no proof of the reason: the failure stands
    return why if proof.search(log) else None


def rerun(run_id: str, url: str) -> bool:
    """Rerun a run's failed jobs; False when GitHub refuses (the failure then stands)."""
    print(f"bootstrap: rerun {CI_RETRY_JOB} (ghcr denied its push) in {url}", file=sys.stderr)
    time.sleep(CI_RERUN_WAIT_S)
    try:
        capture("gh", "run", "rerun", run_id, "--failed")
    except DevError as error:
        print(f"bootstrap: the rerun failed: {error}", file=sys.stderr)
        return False
    return True


def pushed_files(sha: str) -> list[str]:
    """The files a push of ``sha`` changed, as its path filters see them.

    Every file on the first commit (--root); on a later commit (bootstrap resumed after one) those
    it changed against its first parent, a merge included.
    """
    argv = ["diff-tree", "--root", "--diff-merges=first-parent", "--no-commit-id", "--name-only"]
    changed = capture("git", *argv, "-r", "-z", sha)
    return [f for f in changed.split("\0") if f]


def wait_for_ci(sha: str) -> None:
    """Wait for every workflow run on the bootstrap commit; fail naming each one that is not green.

    A run whose first attempt failed only on a denied image-cache push is rerun once (that job
    only); any other failure, a timeout, a cancel or a missing run stays a failure. A release that
    failed only in its publish jobs, because PyPI has no trusted publisher yet (CI_WARN_ONLY), is
    a named warning.
    """
    print("bootstrap: wait for every CI run on the first commit", file=sys.stderr)
    if capture("git", "status", "--porcelain", "--", ".github/workflows"):
        msg = "bootstrap can't judge CI: .github/workflows has changes the pushed commit does not"
        raise DevError(msg)
    states = finished(sha, ci_runs(sha, push_workflows(pushed_files(sha))))
    retried = {
        i: s.get("attempt", 1)
        for i, s in states.items()
        if s["conclusion"] not in CI_GREEN and cache_denied(i, s) and rerun(i, s["url"])
    }
    if retried:
        states = finished(sha, set(states), retried)
    red = [s for s in states.values() if s["conclusion"] not in CI_GREEN]
    warned = [(s, why) for i, s in states.items() if s in red and (why := warning(i, s))]
    if failed := [s for s in red if all(s is not w for w, _ in warned)]:
        names = "; ".join(f"{s['workflowName']} {s['conclusion']}: {s['url']}" for s in failed)
        msg = f"CI is not green for {sha[:12]}: {names}"
        raise DevError(msg)
    names = ", ".join(sorted(s["workflowName"] for s in states.values() if s not in red))
    if warned:
        print(f"bootstrap: done: CI passed ({names}) with warnings:", file=sys.stderr)
    else:
        print(f"bootstrap: done: CI is green ({names})", file=sys.stderr)
    for s, why in warned:
        line = f"bootstrap: warning: {s['workflowName']} {s['conclusion']}: {s['url']}: {why}"
        print(line, file=sys.stderr)


def succeeds(*argv: str) -> bool:
    """A quiet host query: did it exit 0?"""
    return subprocess.run(argv, check=False, capture_output=True, cwd=ROOT).returncode == 0


def noreply_address() -> str:
    """The owner's GitHub noreply address, or its form when `gh` can't say."""
    query = '"\\(.id)+\\(.login)@users.noreply.github.com"'
    found = ""
    with contextlib.suppress(DevError, OSError):  # signed out, offline, or no gh
        found = capture("gh", "api", "user", "--jq", query)
    return found if NOREPLY.fullmatch(found) else "ID+USERNAME@users.noreply.github.com"


def origin_is_public(options: Sequence[str]) -> bool:
    """Whether a push to origin is public. Stop if `gh` can't say: later steps need it too."""
    seen = [""]
    with contextlib.suppress(DevError, OSError):
        urls = capture("git", "remote", "get-url", "--push", "--all", "origin").splitlines()
        view = ("--json", "visibility", "--jq", ".visibility")
        seen = [capture("gh", "repo", "view", url, *view) for url in urls]
    if not all(seen):
        anyway = bootstrap_command([*options, "--publish-email"])
        msg = (
            "a commit has an email address that isn't a GitHub noreply one, and `gh repo view`"
            " can't say if origin is public: check `gh auth status` and the remote's URL, or push"
            f" it anyway with `{anyway}`"
        )
        raise DevError(msg)
    return "PUBLIC" in seen


def check_public_emails(options: Sequence[str]) -> None:
    """Stop if bootstrap would publish an address that is not a GitHub noreply one.

    Before the first commit: the author and committer git would use (`git var` reads the
    environment and every config file, as `git commit` does). After it: those of every commit in
    HEAD's history, already pushed or not. Only the terminal is told the address.
    """
    if "--publish-email" in options:
        return
    committed = succeeds("git", "rev-parse", "--verify", "--quiet", "HEAD")
    if committed:
        log = capture("git", "rev-list", "--no-commit-header", "--format=%ae%x09%ce", "HEAD")
        commits = [line.split("\t") for line in log.splitlines()]  # HEAD's first
    else:
        idents = [capture("git", "var", f"GIT_{who}_IDENT") for who in ("AUTHOR", "COMMITTER")]
        commits = [[ident.rpartition("<")[2].partition(">")[0] for ident in idents]]
    exposed = [{e for e in emails if e and not NOREPLY.fullmatch(e)} for emails in commits]
    if not any(exposed) or ("--public" not in options and not origin_is_public(options)):
        return
    again = bootstrap_command(options)
    addresses = ", ".join(sorted(set().union(*exposed)))
    if any(exposed[1:]):
        advice = f"""\
Commits that have it: {sum(map(bool, exposed))}. Changing git's config doesn't change them: rewrite
the history without it first, then run `{again}`.
How: https://git-scm.com/book/en/v2/Git-Tools-Rewriting-History#_changing_email_addresses_globally"""
    else:
        amend = "    git commit --amend --no-edit --reset-author\n" if committed else ""
        advice = f"""\
To use your noreply address (https://github.com/settings/emails) in this repo:
    git config user.email {noreply_address()}
{amend}    {again}
(author.email, committer.email, GIT_AUTHOR_EMAIL and GIT_COMMITTER_EMAIL outrank it: change any
that is set.)"""
    msg = f"""\
this would be in the public history for good: {addresses}
{advice}
To publish it on purpose:
    {bootstrap_command([*options, "--publish-email"])}"""
    raise DevError(msg)


def bootstrap(args: list[str]) -> None:
    """Lifecycle L1 after `uvx copier copy`: from a fresh copy to a repo on GitHub with green CI.

    git init, `make up` (postCreate `make setup` installs the hooks and writes python/uv.lock), the
    first commit (the hooks run in the devcontainer), then unless --local: `gh repo create` (private
    unless --public), push, `make repo-apply`, and wait for every CI run on that commit. A step
    already done is skipped, so after a failure `make bootstrap` again resumes. It stops before
    it publishes an email address that isn't a GitHub noreply one, and with --public before the
    first commit if the address is known by then (--publish-email allows it).
    """
    if unknown := set(args) - {"--local", "--public", "--publish-email"}:
        msg = f"unknown option(s) {sorted(unknown)}: --local (no GitHub), --public, --publish-email"
        raise DevError(msg)
    if not (ROOT / ".git").exists():
        step(args, "git init", "git", "init", "--quiet", "--initial-branch=main")
    if "--public" in args:
        check_public_emails(args)
    up()
    if not succeeds("git", "rev-parse", "--verify", "--quiet", "HEAD"):
        step(args, "stage the copy", "git", "add", "--all")
        message = "chore: generate from template-core"
        step(args, "first commit (the hooks run)", "git", "commit", "--quiet", "--message", message)
    if "--local" in args:
        publish = bootstrap_command([a for a in args if a != "--local"])
        print(f"bootstrap: done; `{publish}` publishes to GitHub", file=sys.stderr)
        return
    created = succeeds("git", "remote", "get-url", "origin")
    if created or "--public" in args:
        check_public_emails(args)  # again: setup and the hooks have run, and origin may be public
    login: tuple[str, ...] = ()  # origin was there: the owner's own
    if not created:
        login = GH_LOGIN
        visibility = "--public" if "--public" in args else "--private"
        create = ("gh", "repo", "create", answer("project_name"), visibility, "--source", ".")
        step(args, "create the GitHub repo", *create)
    # Not the owner's push.followTags: a tag carries its tagger's address, which nothing checked.
    push = ("push", "--quiet", "--no-follow-tags", "--set-upstream", "origin", "HEAD")
    step(args, "push", "git", *login, *push)
    myself = str(Path(__file__).resolve())
    step(args, "apply the repo settings", sys.executable, myself, "dk", "repo", "apply")
    wait_for_ci(capture("git", "rev-parse", "HEAD"))


def with_words(argv: list[str]) -> list[str]:
    """``argv``, and after `--with-args` the words of $ARGS: nothing in them is expanded or run."""
    if argv[:1] != ["--with-args"]:
        return argv
    value = os.environ.get("ARGS", "")
    try:
        return [*argv[1:], *shlex.split(value)]
    except ValueError as error:
        msg = f"ARGS: {error}: {value!r}"
        raise DevError(msg) from None


def main(argv: list[str]) -> int:
    argv = with_words(argv)
    name, args = "".join(argv[:1]), argv[1:]
    alone = {"env": env, "up": up, "down": down, "clean": clean, "urls": urls}
    alone["mcp"] = lambda: Mcp().serve()
    with_args = {"run": run, "dk": host_dk, "bootstrap": bootstrap}
    if in_devcontainer():  # what `stop`, `hand_over` and `Mcp.attach` call there
        alone |= {"send": send, "relay": relay}
        with_args |= {"receive": receive}
        if args[1:] and not args[2:]:
            with_args |= {"stop": lambda told: stop_here(told[0], int(told[1]))}
    if name in with_args:
        return with_args[name](args) or 0
    if name not in alone or args:
        print(__doc__, file=sys.stderr)
        return 2
    if name == "env":
        devkit_ref()  # the devcontainer CLI, the editor and CI build the image next
    alone[name]()
    return 0


if __name__ == "__main__":
    for heard in STOP_SIGNALS if not in_devcontainer() else ():
        if signal.getsignal(heard) != signal.SIG_IGN:  # as nohup and a background job have it
            signal.signal(heard, interrupted)
    try:
        sys.exit(main(sys.argv[1:]))
    except DevError as error:
        sys.exit(f"dev.py: {error}")
    except Interrupted as stopped:  # end by that signal, as without a handler: make tells by it
        signal.signal(stopped.signum, signal.SIG_DFL)
        os.kill(os.getpid(), stopped.signum)
