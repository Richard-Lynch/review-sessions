"""The built distribution serves every skill pack, outside the source checkout.

The other skill tests read the checkout, so they would pass even if the wheel left the skill
files out. This one builds the wheel offline, from an empty uv cache, with the project's own uv
and build backend (so nothing is fetched), installs it alone into a temporary target, and runs a
child interpreter from a neutral directory with that target first on its path. The child serves
the skills through the app's MCP server twice: natively (the Skills extension) and through the
fallback tools. Both must hand back the same manifest and byte-identical files as the source
tree, CH4's additions included.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import review_sessions
from review_sessions.modules.review.adapters.skills import SKILLS_ROOT

pytestmark = pytest.mark.slow

PROJECT = Path(review_sessions.__file__).resolve().parents[2]
SKILLS = {"review-start", "review-iterate", "review-close"}

CHILD = """
import asyncio, hashlib, json, sys
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension
import review_sessions
from review_sessions.main import build_mcp_server
from review_sessions.modules.review.adapters.skills import packaged_skills
from review_sessions.modules.review.module import build_module


def digest(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


async def main():
    server = build_mcp_server((build_module(packaged_skills()),))
    native, fallback, manifest = {}, {}, {}
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        for entry in await client.list_skills():
            skill = await client.read_skill(entry.uri)
            native[skill.name] = {path: digest(data) for path, data in skill.files.items()}
    async with Client(server) as client:
        listed = (await client.call_tool("review_list_skills", {})).structured_content
        for skill in listed["skills"]:
            manifest[skill["name"]] = {info["path"]: info["digest"] for info in skill["files"]}
            fallback[skill["name"]] = {}
            for info in skill["files"]:
                read = await client.call_tool(
                    "review_read_skill", {"name": skill["name"], "path": info["path"]}
                )
                fallback[skill["name"]][info["path"]] = digest(read.structured_content["text"])
    json.dump(
        {
            "package": review_sessions.__file__,
            "native": native,
            "fallback": fallback,
            "manifest": manifest,
        },
        sys.stdout,
    )


asyncio.run(main())
"""


def source_tree() -> dict[str, dict[str, str]]:
    """Every file of every skill pack in the checkout, by pack and relative path, as sha256."""
    packs: dict[str, dict[str, str]] = {}
    for pack in sorted(path for path in SKILLS_ROOT.iterdir() if path.is_dir()):
        packs[pack.name] = {
            file.relative_to(pack).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in sorted(pack.rglob("*"))
            if file.is_file() and "__pycache__" not in file.parts
        }
    return packs


def run(*args: str, cwd: Path) -> str:
    done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] fixed argv (uv, this interpreter), no shell
        args, cwd=cwd, capture_output=True, text=True, check=False, timeout=300
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_installed_wheel_serves_every_skill_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv = shutil.which("uv")
    assert uv, "uv is part of the devcontainer"
    dist, target, neutral = tmp_path / "dist", tmp_path / "site", tmp_path / "elsewhere"
    neutral.mkdir()
    # An empty cache and --offline: the build backend and the install need nothing fetched.
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    run(uv, "build", "--offline", "--wheel", "--out-dir", str(dist), cwd=PROJECT)
    [wheel] = dist.glob("review_sessions-*.whl")
    expected = source_tree()
    assert set(expected) == SKILLS
    with zipfile.ZipFile(wheel) as archive:
        shipped = set(archive.namelist())
    for pack, files in expected.items():
        for path in files:
            assert f"review_sessions/skills/{pack}/{path}" in shipped, (pack, path)
    run(
        uv,
        "pip",
        "install",
        "--offline",
        "--no-deps",
        "--target",
        str(target),
        "--python",
        sys.executable,
        str(wheel),
        cwd=neutral,
    )
    monkeypatch.setenv("PYTHONPATH", str(target))
    served = json.loads(run(sys.executable, "-P", "-c", CHILD, cwd=neutral))
    assert Path(served["package"]).resolve().is_relative_to(target.resolve())
    assert served["native"] == expected
    assert served["fallback"] == expected
    assert served["manifest"] == {
        pack: {path: f"sha256:{digest}" for path, digest in files.items()}
        for pack, files in expected.items()
    }
