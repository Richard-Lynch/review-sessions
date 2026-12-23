"""Throwaway bearer tokens for the walkthrough's fictional people (`make demo-tokens`).

Writes a JSON list in the shape ``REVIEW_SESSIONS_ACTOR_TOKENS`` takes, with fresh random tokens,
to a gitignored file; `make demo` serves with it. It never prints a token: read the file to use one.
The app itself still refuses to start without the mapping.
"""

import json
import os
import secrets
import sys
from pathlib import Path

PEOPLE = (
    ("ada", "human"),
    ("cleo", "human"),
    ("dev", "human"),
    ("drafting-agent", "agent"),
)


def demo_tokens() -> list[dict[str, str]]:
    """One fresh token per demo person, in the settings' list shape."""
    return [
        {"token": f"demo-{secrets.token_urlsafe(24)}", "id": name, "kind": kind}
        for name, kind in PEOPLE
    ]


def write(path: Path) -> None:
    """Write the demo tokens to ``path``, readable by its owner alone from the first byte.

    The tokens go to a new file created owner-only (never a world-readable file chmodded after),
    which then atomically replaces ``path``, so no reader ever sees a partial or open file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as out:
            out.write(json.dumps(demo_tokens(), indent=2) + "\n")
            out.flush()
            os.fsync(out.fileno())
        Path(staging).replace(path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def main(argv: list[str]) -> int:
    match argv:
        case [target]:
            write(Path(target))
            names = ", ".join(name for name, _ in PEOPLE)
            sys.stdout.write(f"wrote demo tokens for {names} to {target}\n")
            return 0
        case _:
            sys.stderr.write("usage: python -m review_sessions.demo_tokens <file>\n")
            return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
