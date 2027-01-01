# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run that would probably run out of memory is refused before it starts.

``memory_forecast`` estimates the peak from file sizes, turns it into a chance
from surveys that were measured, and refuses. The tests go through the command
and through the two functions a script may call, with the free memory given.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import backend_selection, cli, memory_forecast, memory_headroom, sketch_embeddings
from hypergumbo_core.analyze.all_analyzers import run_all_analyzers
from hypergumbo_core.commands.survey import run_survey
from hypergumbo_core.memory_forecast import (
    FORCE_ENV_VAR, RunWouldNotFitError, chance_of_running_out, forecast,
)


@pytest.fixture(autouse=True)
def _a_machine_with_300_mb(monkeypatch: pytest.MonkeyPatch) -> None:
    """300 MB may be used, no language model is installed, nothing is forced."""
    monkeypatch.delenv(FORCE_ENV_VAR, raising=False)
    _free(monkeypatch, 812)
    monkeypatch.setattr(memory_forecast, "_language_model_mb", lambda: 0)


def _free(monkeypatch: pytest.MonkeyPatch, mb: "int | None") -> None:
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: mb)


def _repo(tmp_path: Path, mb: float = 5.0) -> Path:
    """A repository whose one large file is over every analyzer's own limit:
    it is counted, and a run that is not refused ends soon."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def main():\n    return 1\n")
    (repo / "big.py").write_text("# x\n" * int(mb * 250_000))
    return repo


def test_the_command_refuses_before_it_reads_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    repo, out = _repo(tmp_path), tmp_path / "map.json"
    monkeypatch.setattr("hypergumbo_core.commands.survey.detect_profile", lambda *a, **k: pytest.fail("read"))
    assert cli.main(["survey", str(repo), "--out", str(out)]) == 75
    said = capsys.readouterr().err
    assert "hypergumbo: error: not started. This run has" in said and "% chance" in said
    assert "--force-heavy" in said and FORCE_ENV_VAR in said
    assert not out.exists()


@pytest.mark.parametrize("argv", [["--force-heavy", "survey"], ["survey", "--force-heavy"]])
def test_force_heavy_runs_it_anyway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: "list[str]",
) -> None:
    repo, out = _repo(tmp_path, 1.5), tmp_path / "map.json"
    _free(monkeypatch, 540)
    assert cli.main([*argv, str(repo), "--out", str(out), "--max-file-bytes", "1000"]) == 0
    assert out.exists()


def test_a_path_after_two_dashes_is_not_the_option(tmp_path: Path) -> None:
    assert cli.main(["survey", "--out", str(tmp_path / "map.json"), "--", "--force-heavy"]) != 0
    assert FORCE_ENV_VAR not in memory_forecast.os.environ


def test_a_script_that_calls_the_functions_gets_an_error_it_can_catch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    with pytest.raises(RunWouldNotFitError) as refused:
        run_survey(repo, out_path=tmp_path / "map.json")
    assert refused.value.forecast.chance > 0.8
    with pytest.raises(RunWouldNotFitError):
        run_all_analyzers(repo)
    monkeypatch.setenv(FORCE_ENV_VAR, "1")
    memory_forecast.refuse_if_too_heavy(repo, [repo / "big.py"])


def test_what_fits_or_cannot_be_known_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = [_repo(tmp_path) / "big.py"]
    _free(monkeypatch, 4000)
    memory_forecast.refuse_if_too_heavy(tmp_path, files)
    _free(monkeypatch, None)
    memory_forecast.refuse_if_too_heavy(tmp_path, files)


def test_the_type_checkers_needs_are_added_up_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("a.py", "b.pyi", "c.ts", "d.js"):
        (tmp_path / name).write_text(" " * 2_000_000)
    files = [*tmp_path.iterdir(), tmp_path / "gone.py", tmp_path / "notes.zzz"]
    _free(monkeypatch, 2512)
    both = forecast(files, ["scip_typescript", "scip_python", "scip_go"])
    assert both is not None and both.checkers == ("scip_python", "scip_typescript")
    assert both.estimate_mb == 1000 + 260 * 8 and both.without_checkers_mb == 150 + 70 * 8
    monkeypatch.setattr(backend_selection, "resolved_backend_set", lambda **_: ("scip_python", "scip_typescript"))
    with pytest.raises(RunWouldNotFitError, match="most of it for scip-python and scip-typescript") as refused:
        memory_forecast.refuse_if_too_heavy(tmp_path, files)
    assert "--backend tree-sitter" in str(refused.value)
    _free(monkeypatch, 600)
    with pytest.raises(RunWouldNotFitError) as hopeless:
        memory_forecast.refuse_if_too_heavy(tmp_path, files)
    assert "tree-sitter" not in str(hopeless.value), "that would not fit either"


def test_max_files_bounds_the_analyzers_and_not_the_checkers(tmp_path: Path) -> None:
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text(" " * 2_000_000)
    capped = forecast(tmp_path.iterdir(), ["scip_python"], max_files=1)
    assert capped is not None
    assert (capped.without_checkers_mb, capped.estimate_mb) == (150 + 70 * 2, 1000 + 260 * 4)


@pytest.mark.parametrize("checkers", [False, True])
def test_the_chance_falls_as_the_room_grows(checkers: bool) -> None:
    chances = [chance_of_running_out(1000, room, checkers=checkers) for room in (0, 400, 800, 1000, 1500, 3000)]
    assert chances == sorted(chances, reverse=True) and chances[0] == 1.0
    assert chances[1] > 0.5 and chances[-1] < 0.01


def test_the_odds_never_claim_certainty() -> None:
    assert memory_forecast._odds(0.999) == "more than a 95% chance"
    assert memory_forecast._odds(0.31) == "about a 30% chance"
    assert memory_forecast._odds(0.0) == "about a 5% chance"


def test_the_language_model_counts_where_it_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    installed, weights = [None], [False]
    monkeypatch.setattr(memory_forecast.importlib.util, "find_spec", lambda _name: installed[0])
    monkeypatch.setattr(sketch_embeddings, "_hf_model_is_cached", lambda _name: weights[0])
    assert memory_forecast.estimate_mb({"python": 1.0}, 0, language_model=True) == (220, 220)
    installed[0] = object()  # type: ignore[call-overload]
    assert memory_forecast.estimate_mb({"python": 1.0}, 0, language_model=True) == (1035, 1035)
    weights[0] = True
    assert memory_forecast.estimate_mb({"python": 1.0}, 0, language_model=True) == (1785, 1785)
    assert memory_forecast.estimate_mb({"python": 1.0}, 0, language_model=False) == (220, 220)
