"""Protect shared package files after setup, without changing uv's metadata.

managed by template-core.
"""

import os
import stat
from pathlib import Path


def protect(environment: Path) -> None:
    """Remove write bits from hard-linked regular files outside dist-info directories."""
    if not environment.is_dir():
        return
    # A package inode can be in every checkout and the cache; an edit would change all of them.
    # uv must update dist-info during installs, so it stays writable.
    for root, dirs, files in os.walk(environment, followlinks=False):
        dirs[:] = [name for name in dirs if not name.endswith(".dist-info")]
        for name in files:
            path = Path(root) / name
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and info.st_mode & 0o222:
                path.chmod(stat.S_IMODE(info.st_mode) & ~0o222)


def main() -> None:
    path = os.environ.get("UV_PROJECT_ENVIRONMENT", "")
    # CI and unshared environments have nothing to protect.
    if not path.startswith("/uv/envs/"):
        return
    environment = Path(path)
    protect(environment)
    protect(environment.parent / "ansible-venv")


if __name__ == "__main__":
    main()
