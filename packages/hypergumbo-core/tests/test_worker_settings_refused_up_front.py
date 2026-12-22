# SPDX-License-Identifier: AGPL-3.0-or-later
"""A bad worker setting stops the command before any analysis (WI-jakih).

``HYPERGUMBO_ANALYZER_WORKERS`` and ``HYPERGUMBO_WORKER_STALL_SECONDS`` were
read inside an analyzer pass, the first time it had enough files to fork. A
value that is not a number raised there, the per-pass crash handling recorded
the pass as crashed, and the run went on without it: ``survey`` exited 0 with
every language big enough to fork missing, and said so only as
``pass_crashed=N`` on stderr. Both settings are now read once, before the
command analyses anything, and a bad one exits 2 naming the setting.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import forked_workers
from hypergumbo_core.cli import main

_SETTINGS = [
    ("HYPERGUMBO_ANALYZER_WORKERS", "lots"),
    ("HYPERGUMBO_WORKER_STALL_SECONDS", "soon"),
]


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    return repo


@pytest.mark.parametrize(("name", "value"), _SETTINGS)
def test_a_bad_worker_setting_exits_2_before_any_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], name: str, value: str,
) -> None:
    repo = _repo(tmp_path)
    out = tmp_path / "survey.json"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv(name, value)
    assert main(["survey", str(repo), "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert f"{name}={value!r}" in err, err
    assert "hypergumbo: error:" in err
    assert not out.exists()


@pytest.mark.parametrize(("name", "value"), _SETTINGS)
def test_a_command_that_does_not_analyse_is_not_stopped(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str,
) -> None:
    monkeypatch.setenv(name, value)
    assert main(["catalog-inventory", "--format", "json"]) == 0


def test_good_settings_pass_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "0")
    forked_workers.check_settings()
    monkeypatch.delenv("HYPERGUMBO_ANALYZER_WORKERS")
    monkeypatch.delenv("HYPERGUMBO_WORKER_STALL_SECONDS")
    forked_workers.check_settings()
