"""Run one of web/'s hooks and, if it fails, add its exit status and command on stderr.

managed by template-core.

    python3 run_hook.py <command...>    (.pre-commit-config.yaml)

prek reports a hook that a signal ended (as the kernel does when memory runs out) as `exit code: 1`
and names no signal, which looks like a lint error with no message. The command has this process's
own stdin, stdout and stderr, so this can't tell whether it printed a report. Standard library only.
"""

import shlex
import signal
import subprocess
import sys
from pathlib import Path

EVENTS = Path("/sys/fs/cgroup/memory.events")


def oom_kills() -> int | None:
    """The kernel's count of processes it killed for memory in this container, if it says."""
    try:
        return int(EVENTS.read_text().partition("oom_kill ")[2].split()[0])
    except (OSError, IndexError, ValueError):
        return None


def explain(code: int) -> str:
    """What a failed command's return code says (Popen's: negative for a signal)."""
    try:
        name = signal.Signals(-code if code < 0 else code - 128).name
    except ValueError:
        return f"exit status {code}"
    if code < 0:
        return f"ended by {name} (exit status {128 - code}), so it did not finish"
    # An ordinary status, or a signal that pnpm or a shell passes on this way.
    return f"exit status {code}, which usually means {name}"


def main(command: list[str]) -> int:
    before = oom_kills()
    shown = shlex.join(command)[:100]
    try:
        code = subprocess.Popen(command).wait()
    except OSError as error:
        print(f"run_hook.py: exit status 127, could not start: {shown}\n{error}", file=sys.stderr)
        return 127
    except KeyboardInterrupt:  # Ctrl-C, which reaches the command too
        return 130
    if code:
        note = f"run_hook.py: {explain(code)}: {shown}\n"
        after = oom_kills()
        if before is not None and after is not None and after > before:
            note += "While it ran, the kernel killed a process in this container to free memory:\n"
            note += "try again with less else running.\n"
        note += "If there is no report above, the tool ended without one: run it by itself."
        print(note, file=sys.stderr)
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
