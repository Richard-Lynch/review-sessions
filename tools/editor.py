"""The environments VS Code uses, on the host and in the devcontainer: make them, check them.

managed by template-core.

    python3 tools/editor.py sync     each uv project's .venv, exactly as its uv.lock says
    python3 tools/editor.py check    what the editor finds there; exit 1 if it is not as locked

.vscode/settings.json is the one answer to which projects there are and which interpreter each has:
`<project>/.venv/bin/python`, a path that is the same on the host and in the devcontainer, in the
first checkout and in every worktree. What is there differs: on the host a venv of the checkout's
own (`make editor`), in the devcontainer this checkout's volume, mounted over it (compose.yaml).

`check` reads the settings the editor reads and asks the interpreters they name, so a green check is
about the environment in use, not about another one. It needs no credentials. Stdlib only; needs uv.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / ".vscode" / "settings.json"
PROJECTS = "python-envs.pythonProjects"
INTERPRETERS = ("python.defaultInterpreterPath", "ansible.python.interpreterPath")
WORKSPACE = "${workspaceFolder}/"
PYTHON = Path(".venv", "bin", "python")
SHOWN = ("ansible-core", "ansible-lint", "ruff", "pyrefly")
IN_DEVCONTAINER = os.environ.get("IN_DEVCONTAINER") == "1"
FIX = "run `make setup`" if IN_DEVCONTAINER else "run `make editor`"
# Run by the interpreter that is asked: where its environment is, and what is installed there.
PROBE = """
import importlib.metadata as m, json, platform, sys, sysconfig
have = {}
for name in sys.argv[1:]:
    try:
        have[name] = m.version(name)
    except m.PackageNotFoundError:
        have[name] = None
said = {"prefix": sys.prefix, "site": sysconfig.get_path("purelib")}
print(json.dumps(said | {"python": platform.python_version(), "have": have}))
"""
# JSON with comments, as VS Code reads its settings: a string is matched first, so that what looks
# like a comment or a trailing comma inside one stays.
STRING = r'"(?:\\.|[^"\\])*"'
COMMENT = re.compile(rf"{STRING}|//[^\n]*|/\*.*?\*/", re.DOTALL)
TRAILING_COMMA = re.compile(rf"{STRING}|,(?=\s*[\]}}])", re.DOTALL)


class EditorError(Exception):
    """An environment the editor would use is missing or wrong; the message says which and why."""


class NoAnswerError(EditorError):
    """An interpreter that does not run: `sync` makes it again."""


@dataclass(frozen=True)
class Found:
    """What a project's interpreter says of itself."""

    prefix: Path
    site: Path  # where its packages are
    python: str
    have: dict[str, str | None]


@dataclass(frozen=True)
class Settings:
    """What .vscode/settings.json says of Python."""

    projects: tuple[Path, ...]
    interpreters: dict[str, Path]  # by setting


def inside(value: object, setting: str) -> Path:
    """``value`` as a path in this checkout."""
    if not isinstance(value, str) or not value:
        msg = f".vscode/settings.json: {setting} is no path"
        raise EditorError(msg)
    path = Path(os.path.normpath(ROOT / value.removeprefix(WORKSPACE)))
    if not path.is_relative_to(ROOT) or "${" in value.removeprefix(WORKSPACE):
        msg = f".vscode/settings.json: {setting} is not a path in this checkout"
        raise EditorError(msg)
    return path


def plain(text: str) -> str:
    """JSON with comments and trailing commas as JSON; each line keeps its number."""

    def blank(match: re.Match[str]) -> str:
        return match[0] if match[0].startswith('"') else " " + "\n" * match[0].count("\n")

    return TRAILING_COMMA.sub(blank, COMMENT.sub(blank, text))


def read_settings() -> Settings:
    try:
        text = SETTINGS.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        msg = ".vscode/settings.json is gone: the editor would guess at an interpreter"
        raise EditorError(msg) from None
    except UnicodeDecodeError:
        msg = ".vscode/settings.json is not UTF-8"
        raise EditorError(msg) from None
    if re.search(r"^<{7} ", text, re.MULTILINE):
        msg = ".vscode/settings.json has an update's conflict in it: keep your settings and these"
        raise EditorError(msg)
    try:
        found = json.loads(plain(text))
    except ValueError as error:
        msg = f".vscode/settings.json is not JSON with comments: {error}"
        raise EditorError(msg) from None
    listed = found.get(PROJECTS) if isinstance(found, dict) else None
    if not isinstance(listed, list):
        msg = f".vscode/settings.json has no list {PROJECTS}"
        raise EditorError(msg)
    projects = [
        inside(entry.get("path") if isinstance(entry, dict) else None, PROJECTS) for entry in listed
    ]
    return Settings(
        projects=tuple(projects),
        interpreters={key: inside(found[key], key) for key in INTERPRETERS if key in found},
    )


def name(project: Path) -> str:
    return project.relative_to(ROOT).as_posix()


def install_path(project: Path) -> Path:
    """Use the shared mount when it is the same environment the editor sees."""
    editor_venv = project / ".venv"
    active = os.environ.get("UV_PROJECT_ENVIRONMENT")
    if not IN_DEVCONTAINER or not active or not editor_venv.is_dir():
        return editor_venv
    environment = Path(active)
    for candidate in (environment, environment.parent / "ansible-venv"):
        if candidate.is_dir() and candidate.samefile(editor_venv):
            return candidate
    return editor_venv


def uv(project: Path, *options: str) -> subprocess.CompletedProcess[str]:
    """`uv sync` for the project's own .venv, whatever environment this runs in."""
    if not shutil.which("uv"):
        msg = "no uv on PATH (https://docs.astral.sh/uv/): it makes the environments"
        raise EditorError(msg)
    for needed in ("pyproject.toml", "uv.lock"):
        if not (project / needed).is_file():
            hint = " (`make setup` writes a stack's; for a project of your own, `uv lock`)"
            msg = f"{name(project)}/{needed} is missing{hint if needed == 'uv.lock' else ''}"
            raise EditorError(msg)
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    target = install_path(project)
    env["UV_PROJECT_ENVIRONMENT"] = str(target)
    shared = target != project / ".venv" and "--check" not in options

    def attempt() -> subprocess.CompletedProcess[str]:
        if shared and not (target / "pyvenv.cfg").is_file():
            # Scripts must also run through the editor's second mount of the same directory.
            created = subprocess.run(
                ["uv", "--directory", str(project), "venv", "--relocatable", str(target)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if created.returncode:
                return created
        return subprocess.run(
            ["uv", "--directory", str(project), "sync", "--all-groups", *options],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    existed = shared and (target / "pyvenv.cfg").is_file()
    done = attempt()
    if done.returncode and existed and not (target / "pyvenv.cfg").is_file():
        # uv may empty the root-owned mount but cannot replace it when its interpreter is gone.
        return attempt()
    return done


def refuse_links(project: Path) -> None:
    """Fail if the project's environment, or a directory in it, is really another place's.

    Before anything runs or writes there: uv follows such a link, and would install this checkout's
    lock into the environment of another.
    """
    venv = project / ".venv"
    parts = [venv / "bin", venv / "lib", *venv.glob("lib/python*")]
    for path in (project, venv, *parts, *venv.glob("lib/python*/site-packages")):
        if path.resolve() != path:  # ROOT is resolved, so only a link on the way can differ
            msg = f"{name(project)}: {name(path)} is a link, not its own: remove the link and {FIX}"
            raise EditorError(msg)


def validated(answer: str) -> Found:
    """PROBE's answer; ValueError names the field that is not as it should be."""
    try:
        said = json.loads(answer)
    except ValueError:
        msg = "not JSON"
        raise ValueError(msg) from None
    if not isinstance(said, dict):
        msg = "not an object"
        raise ValueError(msg)
    prefix, site, python, have = (said.get(key) for key in ("prefix", "site", "python", "have"))
    for key, value in (("prefix", prefix), ("site", site)):
        if not isinstance(value, str) or not Path(value).is_absolute():
            msg = f"{key} is no absolute path"
            raise ValueError(msg)
    if not isinstance(python, str) or not python:
        msg = "python is no version"
        raise ValueError(msg)
    if not isinstance(have, dict) or set(have) != set(SHOWN):
        msg = "have does not say which tools there are"
        raise ValueError(msg)
    if not all(version is None or isinstance(version, str) for version in have.values()):
        msg = "have has a version that is no text"
        raise ValueError(msg)
    return Found(prefix=Path(str(prefix)), site=Path(str(site)), python=python, have=have)


def ask(project: Path) -> Found:
    """What the project's interpreter says, once it is known to be the project's own."""
    python = project / PYTHON
    try:
        done = subprocess.run(
            [str(python), "-c", PROBE, *SHOWN], capture_output=True, text=True, check=False
        )
    except OSError as error:  # no program, or one for another system
        msg = f"{name(project)}: {name(python)} does not run ({error.strerror}): {FIX}"
        raise NoAnswerError(msg) from None
    if done.returncode:
        msg = f"{name(project)}: {name(python)} does not run: {FIX}:\n{done.stderr.strip()}"
        raise NoAnswerError(msg)
    try:
        found = validated(done.stdout)
    except ValueError as error:
        msg = f"{name(project)}: {name(python)} gave no valid answer: {error}"
        raise EditorError(msg) from None
    if found.prefix.resolve() != project / ".venv":
        msg = f"{name(project)}: {name(python)} is an interpreter of {found.prefix}, not its own"
        raise EditorError(msg)
    return found


def sync(project: Path) -> None:
    refuse_links(project)
    if (project / PYTHON).is_file():  # uv installs where this one says it is
        try:
            ask(project)
        except NoAnswerError as error:
            print(f"editor.py: {error}\nuv makes it again", file=sys.stderr)
    done = uv(project, "--locked")
    if done.returncode:
        msg = f"{name(project)}: uv could not install what uv.lock says:\n{done.stderr.strip()}"
        raise EditorError(msg)


def as_locked(project: Path) -> Found:
    """The project's own interpreter, once it has what uv.lock says."""
    refuse_links(project)
    if not (project / PYTHON).is_file():
        msg = f"{name(project)}: no interpreter at {name(project / PYTHON)}: {FIX}"
        raise EditorError(msg)
    found = ask(project)
    locked = uv(project, "--frozen", "--check")
    if locked.returncode:
        msg = f"{name(project)}: .venv is not what uv.lock says; {FIX}:\n{locked.stderr.strip()}"
        raise EditorError(msg)
    return found


def ansible_config(project: Path, site: Path) -> str:
    """The configuration file Ansible uses in ``project``: its own ansible.cfg if it has one.

    ``site``: where the environment's packages are, and so where the ansible-core that answers has to
    be. The command names its Python by path: in a copy of a checkout, that is still the first one's.
    """
    command = project / ".venv" / "bin" / "ansible"
    try:
        done = subprocess.run(
            [str(command), "--version"], cwd=project, capture_output=True, text=True, check=False
        )
    except OSError as error:
        msg = f"{name(project)}: {name(command)} does not run ({error.strerror}): {FIX}"
        raise EditorError(msg) from None
    said = re.search(r"^\s*config file = (.+)$", done.stdout, re.MULTILINE)
    module = re.search(r"^\s*ansible python module location = (.+)$", done.stdout, re.MULTILINE)
    if done.returncode or not said or not module:
        msg = f"{name(project)}: `ansible --version` failed or lacks a line: {done.stderr.strip()}"
        raise EditorError(msg)
    # samefile: the devcontainer has one volume at two paths, and installed by the other one
    there = Path(module[1]).parent
    if not there.is_dir() or not there.samefile(site):
        fix = f"remove {name(project / '.venv')} and {FIX}"
        msg = (
            f"{name(project)}: {name(command)} runs the ansible-core of {there}, not its own: {fix}"
        )
        raise EditorError(msg)
    own = project / "ansible.cfg"
    if own.is_file() and Path(said[1]).resolve() != own.resolve():
        msg = f"{name(project)}: Ansible uses the configuration {said[1]}, not {name(own)}"
        raise EditorError(msg)
    return said[1]


def check(project: Path) -> str:
    """One line on the project's environment."""
    found = as_locked(project)
    tools = [f"Python {found.python}"]
    tools += [f"{tool} {version}" for tool, version in found.have.items() if version]
    if found.have["ansible-core"]:
        tools.append(f"ansible config {ansible_config(project, found.site)}")
    return f"{name(project)}: {project / PYTHON}: {', '.join(tools)}"


def main(argv: list[str]) -> int:
    if argv not in (["sync"], ["check"]):
        print(__doc__, file=sys.stderr)
        return 2
    failed = 0
    try:
        settings = read_settings()
        for setting, path in settings.interpreters.items():
            if path not in [project / PYTHON for project in settings.projects]:
                msg = f".vscode/settings.json: {setting} is no .venv of a project in {PROJECTS}"
                raise EditorError(msg)
    except EditorError as error:
        print(f"editor.py: {error}", file=sys.stderr)
        return 1
    for project in settings.projects:  # each one, so that one run names all that is wrong
        try:
            if argv == ["sync"]:
                sync(project)
            else:
                print(check(project))
        except EditorError as error:
            print(f"editor.py: {error}", file=sys.stderr)
            failed = 1
    if not settings.projects:
        print("no Python project here: the editor needs no environment")
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
