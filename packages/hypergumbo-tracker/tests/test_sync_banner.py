# SPDX-License-Identifier: MPL-2.0
"""The auto-sync banner is printed only where it informs.

After a command that changed the tracker, in a repository with the sync
remote: the banner (hypergumbo's agents rely on its "do NOT push" line).
After one in a repository without it: one line saying the changes stay local,
and no auto-sync attempt. After a read-only command: neither.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from helpers import make_test_config_dict
from hypergumbo_tracker.cli import main

_BANNER = "Auto-sync is AUTOMATIC"
_LOCAL = "tracker changes stay in this clone"


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_agent_uid: None) -> Path:
    """A git repo with a tracker whose config has no ``sync`` section (origin)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    agent = repo / ".agent"
    for sub in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
        (agent / sub).mkdir(parents=True)
    (agent / "tracker" / "config.yaml").write_text(yaml.dump(make_test_config_dict()))
    monkeypatch.chdir(repo)
    return repo


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 0, capsys.readouterr()
    return capsys.readouterr().err


def _add(capsys: pytest.CaptureFixture[str]) -> str:
    return _run(["add", "--kind", "work_item", "--title", "T"], capsys)


@pytest.mark.parametrize("with_remote", [False, True])
@pytest.mark.parametrize("argv", [["list"], ["ready"], ["count-todos"]])
def test_read_only_commands_print_neither(
    argv: list[str], with_remote: bool, repo: Path,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "0")
    if with_remote:
        subprocess.run(
            ["git", "remote", "add", "origin", "https://github.com/o/r.git"],  # noqa: S607
            check=True,
        )
    _add(capsys)
    err = _run(argv, capsys)
    assert _BANNER not in err
    assert _LOCAL not in err


def test_mutation_without_a_remote_says_changes_stay_local(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One line, no banner, and no auto-sync attempt even past the threshold."""
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "1")
    err = _add(capsys)
    assert err.count(_LOCAL) == 1
    assert "No remote 'origin' (sync.remote)" in err
    assert _BANNER not in err
    assert "auto-sync:" not in err  # its messages: syncing, preflight failed


def test_mutation_names_the_configured_remote(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "0")
    (repo / ".agent" / "tracker" / "config.yaml").write_text(yaml.dump(
        make_test_config_dict(sync={"remote": "upstream", "branch": "main"}),
    ))
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/o/r.git"],  # noqa: S607
        check=True,
    )
    assert "No remote 'upstream' (sync.remote)" in _add(capsys)


def test_mutation_with_the_remote_prints_the_banner(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hypergumbo's setup: a config without ``sync`` and an ``origin`` remote."""
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "0")
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/o/r.git"],  # noqa: S607
        check=True,
    )
    err = _add(capsys)
    assert _BANNER in err
    assert _LOCAL not in err
