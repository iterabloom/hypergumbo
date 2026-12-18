# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run that runs out of memory stops, loudly, with its own exit code.

The guard between an analyzer's files raises ``MemoryPressureError`` when the
headroom falls below ``HYPERGUMBO_MIN_MEMORY_MB``. It used to be contained
like any crash: the analyzer orchestrator recorded the pass as
``pass_crashed`` and the run went on, wrote a partial map and exited 0, and
``verify-claims`` then read the map as "no call edges at all (empty, wrong
directory, or unanalyzable input)". Four CI tests failed on a memory-starved
runner with messages that pointed everywhere but at the memory.

Now nothing on the run's path contains it (the orchestrators:
``test_orchestrator_fail_open``; the per-file guard:
``test_file_failure_isolation``; the sketch's two fallbacks: below), and
``cli`` answers it, and a plain ``MemoryError``, with ``EXIT_OUT_OF_MEMORY``
(75, ``EX_TEMPFAIL``) and a message naming the pass, the file, the numbers
and the variable. The map is not written.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 - runs this interpreter on a scratch repo
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hypergumbo_core import cli, memory_headroom, sketch
from hypergumbo_core.analyze.base import MemoryPressureError


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    # Bash, so a run that got past the phases would analyse something.
    (repo / "app.sh").write_text("main() {\n  helper\n}\nhelper() {\n  echo hi\n}\n")
    return repo


def test_the_sketch_auto_survey_does_not_swallow_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A failed auto-survey falls back to direct analysis; one that ran out
    of memory must not, or the sketch is built from nothing at exit 0."""
    monkeypatch.setattr(sketch, "_peek_cached_results", lambda *a, **k: None)

    def _oom(*args, **kwargs):
        raise MemoryPressureError(available_mb=1, threshold_mb=512)

    monkeypatch.setattr(cli, "run_behavior_map", _oom)
    with pytest.raises(MemoryPressureError):
        sketch._discover_or_survey(tmp_path, False, lambda _msg: None)


def test_the_sketch_direct_analysis_does_not_swallow_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import hypergumbo_lang_mainstream.py as py_module

    def _oom(repo_root):
        raise MemoryError()

    monkeypatch.setattr(py_module, "analyze_python", _oom)
    monkeypatch.setattr(sketch, "LANGUAGE_ANALYZERS", [
        (frozenset({"python"}), "py", "analyze_python", "Python"),
    ])
    profile = SimpleNamespace(languages={"python": object()})
    with pytest.raises(MemoryError):
        sketch._run_analysis(tmp_path, profile)  # type: ignore[arg-type]


def _assert_stopped(code: int, err: str) -> None:
    assert code == cli.EXIT_OUT_OF_MEMORY == 75
    assert "hypergumbo: error: stopped: out of memory" in err
    assert "HYPERGUMBO_MIN_MEMORY_MB" in err
    assert "The run did not finish" in err
    assert "internal error" not in err


def test_the_cli_stops_with_its_own_code_and_writes_no_map(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The production path, in process: the guard fires at the survey's first
    phase, and ``survey`` stops with 75, names the phase, and leaves no
    survey behind. (That every analyzer's loop fires it too:
    ``test_memory_guard_every_analyzer``.)"""
    repo = _repo(tmp_path)
    out = tmp_path / "survey.json"
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 10**9)
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 3000)
    code = cli.main(["survey", str(repo), "--out", str(out)])
    err = capsys.readouterr().err
    _assert_stopped(code, err)
    assert "(3000 MB)" in err and f"({10**9} MB)" in err
    # The survey's first phase is the first place it checks.
    assert "(Indexing files)" in err
    assert "its behavior map was not written" in err
    assert not out.exists()


def test_a_plain_memory_error_stops_the_same_way(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    def _oom(*args, **kwargs):
        raise MemoryError("cannot allocate")

    monkeypatch.setattr(cli, "run_survey", _oom)
    code = cli.main(["survey", str(_repo(tmp_path)), "--out", str(tmp_path / "s.json")])
    err = capsys.readouterr().err
    _assert_stopped(code, err)
    assert "MemoryError: cannot allocate" in err


def test_a_subprocess_run_with_a_huge_threshold_exits_75(tmp_path: Path) -> None:
    """The filed shape, end to end: ``HYPERGUMBO_MIN_MEMORY_MB`` set beyond
    any machine. (A subprocess gives no coverage; the in-process test above
    covers the lines.)"""
    repo = _repo(tmp_path)
    out = tmp_path / "survey.json"
    env = dict(os.environ, HYPERGUMBO_MIN_MEMORY_MB=str(10**9),
               XDG_CACHE_HOME=str(tmp_path / "cache"))
    proc = subprocess.run(  # nosec B603 - fixed argv, this interpreter
        [sys.executable, "-m", "hypergumbo_core", "survey", str(repo), "--out", str(out)],
        capture_output=True, text=True, env=env, timeout=300, check=False,
    )
    _assert_stopped(proc.returncode, proc.stderr)
    assert "(Indexing files)" in proc.stderr
    assert not out.exists()
