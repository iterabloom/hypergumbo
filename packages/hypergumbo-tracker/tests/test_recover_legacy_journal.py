# SPDX-License-Identifier: MPL-2.0
"""Recovery finds ops journalled under the original root after an upgrade.

A repository with no config file runs on the built-in defaults, whose
``paths.state_dir`` is ``xdg``: after the upgrade its ops are journalled
under ``$XDG_STATE_HOME/hypergumbo-tracker/journal``. Ops journalled BEFORE
the upgrade are under ``~/hypergumbo_lab_notebook/tracker-ops-journal``, so
``recover`` and ``reconcile`` read that root too whenever the active one is
another (active first), and say which root each restore came from.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from helpers import make_test_config_dict
from hypergumbo_tracker.cli import main


@pytest.fixture()
def repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_human_uid: None,
) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("HYPERGUMBO_TRACKER_JOURNAL_ROOT", raising=False)
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "0")
    repo = tmp_path / "repoB"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    monkeypatch.chdir(repo)
    return repo


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    out, err = capsys.readouterr()
    assert exc.value.code == 0, out + err
    return out + err


def _ops(repo: Path) -> list[Path]:
    return sorted((repo / ".agent").rglob(".WI-*.ops"))


@pytest.mark.parametrize("command", ["recover", "reconcile"])
def test_an_op_journalled_before_the_upgrade_is_recovered(
    command: str, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Before the upgrade: no config file, so (as then) no paths.state_dir.
    _run(["init"], capsys)
    config = repo / ".agent" / "tracker" / "config.yaml"
    config.write_text(yaml.dump(make_test_config_dict()))
    _run(["add", "--kind", "work_item", "--title", "Before"], capsys)
    [op] = _ops(repo)
    legacy = tmp_path / "home" / "hypergumbo_lab_notebook" / "tracker-ops-journal"
    assert list(legacy.rglob(op.name)), "the op was journalled under the old root"

    # The upgrade: no config file any more, the built-in defaults (xdg) apply.
    config.unlink()
    op.unlink()
    printed = _run([command], capsys)

    assert op.is_file()
    assert "Before" in op.read_text()
    xdg = tmp_path / "state" / "hypergumbo-tracker" / "journal"
    assert printed.index(str(xdg)) < printed.index(str(legacy))  # active first
    restored_line = next(
        line for line in printed.splitlines() if "ops file(s) from" in line
    )
    assert str(legacy) in restored_line


def test_the_legacy_root_is_read_once_when_it_is_the_active_one(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _run(["init"], capsys)
    (repo / ".agent" / "tracker" / "config.yaml").write_text(
        yaml.dump(make_test_config_dict())
    )
    printed = _run(["recover"], capsys)
    legacy = tmp_path / "home" / "hypergumbo_lab_notebook" / "tracker-ops-journal"
    assert printed.count(str(legacy)) == 1
    assert "hypergumbo-tracker/journal" not in printed
