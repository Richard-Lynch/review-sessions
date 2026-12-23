"""The walkthrough's throwaway tokens: settings accept them, and none is ever printed."""

import json
import os
from pathlib import Path

import pytest

from review_sessions import demo_tokens
from review_sessions.demo_tokens import PEOPLE, main
from review_sessions.settings import Settings


def test_writes_tokens_the_settings_accept_and_prints_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "logs" / "demo-tokens.json"
    assert main([str(target)]) == 0
    tokens = json.loads(target.read_text())
    settings = Settings.model_validate({"cors_origins": (), "actor_tokens": tokens})
    actors = settings.token_actors()
    assert sorted(a.id for a in actors.values()) == sorted(name for name, _ in PEOPLE)
    assert target.stat().st_mode & 0o777 == 0o600
    shown = capsys.readouterr().out
    assert all(entry["token"] not in shown for entry in tokens)


def test_fresh_tokens_each_time(tmp_path: Path) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    main([str(first)])
    main([str(second)])
    assert json.loads(first.read_text()) != json.loads(second.read_text())


def test_needs_exactly_one_path(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_the_file_is_owner_only_from_creation_and_replaced_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "demo-tokens.json"
    target.write_text("old")
    target.chmod(0o644)  # an earlier, wider file must not lend its mode to the new tokens
    seen: list[tuple[int, str]] = []
    replace = os.replace

    def watched(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        # The moment before the tokens become visible at the target: already owner-only, whole.
        seen.append((Path(source).stat().st_mode & 0o777, Path(source).read_text()))
        replace(source, destination)

    monkeypatch.setattr(demo_tokens.os, "replace", watched)
    assert main([str(target)]) == 0
    [(mode, text)] = seen
    assert mode == 0o600
    assert json.loads(text) == json.loads(target.read_text())
    assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["demo-tokens.json"]


def test_a_failed_write_leaves_no_staging_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(demo_tokens.os, "fsync", broken)
    with pytest.raises(OSError, match="disk full"):
        main([str(tmp_path / "demo-tokens.json")])
    assert list(tmp_path.iterdir()) == []
