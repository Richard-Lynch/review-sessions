"""Run the prek hooks over every file git doesn't ignore, the ones not yet added included.

managed by template-core.

    python3 make/prek_lint.py <prek run's arguments...>    (each layer's lint, in the devcontainer)

`prek run --all-files` takes only the files git tracks, so a new one passed the gate and failed at
the commit hook. Here prek gets the tracked files as before (`--directory .`) and the new ones by
name, on stdin. Nothing writes to git's index. Standard library only.

prek sees that a hook rewrote a file through `git diff`, which leaves new files out, so a formatter
would fix one and pass. This compares what git would record of each, before and after, and fails
naming those that changed, and any it can't read. A new file that a hook makes is not looked at.

For a tracked file that a hook rewrote prek fails, but doesn't say which one or what to do: when it
has failed, this names those too.
"""

import hashlib
import itertools
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

NEW_FILES = ["git", "ls-files", "-z", "--others", "--exclude-standard"]
EDITED = ["git", "diff", "--name-only", "-z"]  # the tracked files that differ from the index
# --refresh: otherwise prek remembers for an hour which directories have hooks, missing a new one.
PREK = ["prek", "run", "--refresh", "--directory", ".", "--files0-from", "-"]
UNREADABLE = "unreadable"
Snapshot = tuple[object, ...] | None  # None: no such file


def snapshot(name: bytes) -> Snapshot:
    """What git would record: a file's content and executable bit, a symlink's target."""
    path = Path(os.fsdecode(name))
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            # ruff: ignore[os-readlink] a Path would drop a `./` that git records
            return "symlink", os.readlink(path)
        if stat.S_ISREG(mode):
            # O_NONBLOCK and the second look: a hook may put a FIFO here meanwhile.
            with os.fdopen(
                os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
            ) as file:
                mode = os.fstat(file.fileno()).st_mode
                if stat.S_ISREG(mode):
                    return "file", mode & stat.S_IXUSR, hashlib.file_digest(file, "sha256").digest()
    except OSError as error:
        gone = isinstance(error, FileNotFoundError | NotADirectoryError)
        return None if gone else (UNREADABLE, error.strerror)
    return "special", stat.S_IFMT(mode)  # a FIFO, socket or device: never read


def edited() -> dict[bytes, Snapshot]:
    listed = subprocess.run(EDITED, stdout=subprocess.PIPE, check=False)
    return {name: snapshot(name) for name in listed.stdout.split(b"\0") if name}


def takes(name: bytes, seen: Snapshot) -> bool:
    """Whether prek can be given it: it stops at a symlink loop, and waits on a FIFO."""
    return seen is not None and (
        seen[0] == "file" or (seen[0] == "symlink" and Path(os.fsdecode(name)).exists())
    )


def report(problem: str, names: list[bytes]) -> bool:
    if names:
        print(problem, *(f"  {name.decode(errors='backslashreplace')}" for name in names), sep="\n")
    return bool(names)


def calls_this(layer: str) -> bool:
    """Whether a recipe runs this script: in the layer's make files, or naming it in project.mk."""
    lines = [ln for mk in Path(layer).glob("*.mk") for ln in mk.read_text().splitlines()]
    if (project := Path("project.mk")).is_file():
        lines += [ln for ln in project.read_text().splitlines() if layer in ln]
    return any("prek_lint.py" in ln.partition("#")[0] for ln in lines)


def warn_left_out(args: list[str], names: list[bytes]) -> None:
    """The core's run skips the layers that lint themselves: say if one leaves its new files out."""
    skipped = [value for flag, value in itertools.pairwise(args) if flag == "--skip"]
    for layer in (f"{value.rstrip('/')}/" for value in skipped):
        new = [n.decode(errors="backslashreplace") for n in names if n.startswith(layer.encode())]
        if new and not calls_this(layer):
            some = ", ".join(new[:3])
            print(f"Warning: the lint of {layer} leaves out its {len(new)} new file(s): see {some}")
            print(
                f"  In its recipe ({layer}stack.mk or project.mk), replace `prek run --all-files`"
            )
            print("  with `python3 make/prek_lint.py`.")


def push_stage(args: list[str], names: list[bytes]) -> int:
    """Run the hooks that are only for the push stage.

    No git hook does (D228), so a project's `stages: [pre-push]` hooks would run nowhere. A hook
    of every stage ran already.
    """
    listing = ["prek", "list", "--refresh", "--hook-stage", "pre-push", "--output-format=json"]
    listed = subprocess.run(listing, stdout=subprocess.PIPE, text=True, check=False)
    if listed.returncode:
        return listed.returncode
    hooks = json.loads(listed.stdout)
    if all("pre-commit" in hook["stages"] for hook in hooks):
        return 0
    skip = [f"--skip={hook['full_id']}" for hook in hooks if "pre-commit" in hook["stages"]]
    # What a hook of the first run left unreadable, or made a FIFO, is not given again.
    given = b"\0".join(name for name in names if takes(name, snapshot(name)))
    argv = [*PREK, "--stage", "pre-push", *args, *skip]
    return subprocess.run(argv, input=given, check=False).returncode


def main(args: list[str]) -> int:
    listed = subprocess.run(NEW_FILES, stdout=subprocess.PIPE, check=False)
    if listed.returncode:  # git said why
        return listed.returncode
    # Only a nested repository or another worktree ends in a slash: not this checkout's files.
    names = [name for name in listed.stdout.split(b"\0") if name and not name.endswith(b"/")]
    before = {name: snapshot(name) for name in names}
    given = b"\0".join(name for name, seen in before.items() if takes(name, seen))
    edits = edited()
    code = subprocess.run([*PREK, *args], input=given, check=False).returncode
    if not any(arg == "--stage" or arg.startswith("--stage=") for arg in args):  # one is asked for
        code = code or push_stage(args, names)
    report(
        "Not given to the hooks, new symlinks that lead nowhere:",
        [n for n, seen in before.items() if seen and seen[0] == "symlink" and not takes(n, seen)],
    )
    unreadable = report(
        "Can't read these new files, so no hook checked them:",
        [name for name, seen in before.items() if seen and seen[0] == UNREADABLE],
    )
    rewritten = [name for name, seen in before.items() if snapshot(name) != seen]
    if code:  # only then has a hook changed a tracked file: not every edit during the run is one
        rewritten += sorted({name for name, _ in edits.items() ^ edited().items()})
    changed = report(
        "Hooks changed these files, which fails this run. Look at them, then run it again:",
        rewritten,
    )
    warn_left_out(args, names)
    return code or int(unreadable or changed)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:  # Ctrl-C, which reaches prek too
        sys.exit(130)
