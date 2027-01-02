# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run counts what the user's other runs will still take.

The other run is a real process, a sleeping one, so that its start time, its
memory and its death are the kernel's answers. The free memory is given.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from hypergumbo_core import backend_selection, cli, memory_forecast, memory_headroom, memory_reservations
from hypergumbo_core.analyze.all_analyzers import run_all_analyzers
from hypergumbo_core.commands.survey import run_survey
from hypergumbo_core.memory_forecast import FORCE_ENV_VAR, WAIT_ENV_VAR, RunWouldNotFitError, refuse_if_too_heavy
from hypergumbo_core.memory_reservations import AFTER, CHECKING, Entry, InTheWay, settle, state_path
from hypergumbo_core.safety_zones import user_state_update


@pytest.fixture(autouse=True)
def _a_machine_with_2_000_mb_to_use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(FORCE_ENV_VAR, raising=False)
    monkeypatch.setattr(memory_reservations, "_mine", None)  # a test that only asks gives nothing back
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 2512)


@pytest.fixture
def other() -> "Iterator[subprocess.Popen[bytes]]":
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    yield process
    process.kill()
    process.wait()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """It needs 500 MB: one file no analyzer opens."""
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "big.py").write_text("# x\n" * 1_250_000)
    return tmp_path / "repo"


def _going(pid: int, *, checking_mb: int = 0, after_mb: int = 1900) -> None:
    """Another run has started and written its entry."""
    assert settle(lambda _others: Entry(
        pid, 0, "hypergumbo on /elsewhere", 0.0, CHECKING if checking_mb else AFTER, checking_mb, after_mb))


def _entries() -> List[Any]:
    return list(json.loads(state_path().read_text())["runs"])


def _ask(repo: Path) -> None:
    refuse_if_too_heavy(repo, [repo / "big.py"])


def test_a_run_that_would_not_fit_beside_another_is_refused_and_told_which(
    repo: Path, tmp_path: Path, other: "subprocess.Popen[bytes]", capsys: pytest.CaptureFixture[str],
) -> None:
    _going(other.pid, checking_mb=1900, after_mb=300)
    assert cli.main(["survey", str(repo), "--out", str(tmp_path / "m.json")]) == 75
    said = capsys.readouterr().err
    assert f"In the way: hypergumbo on /elsewhere (process {other.pid}), type checker running, going for" in said
    assert "--wait-for-memory" in said and WAIT_ENV_VAR in said
    assert [one["pid"] for one in _entries()] == [other.pid]


def test_an_entry_of_a_killed_run_counts_for_nothing(repo: Path, other: "subprocess.Popen[bytes]") -> None:
    _going(other.pid)
    with pytest.raises(RunWouldNotFitError):
        _ask(repo)
    other.send_signal(signal.SIGKILL)
    other.wait()
    _ask(repo)
    assert [one["pid"] for one in _entries()] == [os.getpid()]


def test_a_number_given_to_another_program_counts_for_nothing(
    repo: Path, other: "subprocess.Popen[bytes]",
) -> None:
    _going(other.pid)
    user_state_update(state_path(), lambda text: text.replace('"born": ', '"born": 1'))
    _ask(repo)


def test_what_a_run_holds_already_is_not_counted_twice(other: "subprocess.Popen[bytes]") -> None:
    _going(other.pid, after_mb=1)
    seen: List[InTheWay] = []
    settle(seen.extend)  # type: ignore[arg-type, func-returns-value]
    assert [one.untaken_mb for one in seen] == [0] and seen[0].taken_mb >= 1


def test_waiting_ends_when_the_other_s_type_checker_does(
    repo: Path, other: "subprocess.Popen[bytes]", monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _going(other.pid, checking_mb=1900, after_mb=300)
    monkeypatch.setenv(WAIT_ENV_VAR, "1")
    looks = []

    def sleep(_seconds: float) -> None:
        looks.append(1)
        if len(looks) == 2:
            _going(other.pid, after_mb=300)

    refuse_if_too_heavy(repo, [repo / "big.py"], sleep=sleep)
    said = capsys.readouterr().err
    assert len(looks) == 2 and said.count("waiting for memory. hypergumbo on /elsewhere") == 1
    assert "there is room now" in said


def test_a_run_that_would_not_fit_alone_does_not_wait(
    repo: Path, other: "subprocess.Popen[bytes]", monkeypatch: pytest.MonkeyPatch,
) -> None:
    _going(other.pid)
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 700)
    with pytest.raises(RunWouldNotFitError) as refused:
        refuse_if_too_heavy(repo, [repo / "big.py"], sleep=lambda _s: pytest.fail("waited"))
    assert "In the way" not in str(refused.value)


@pytest.mark.parametrize("flag, variable", [
    ("--wait-for-memory", WAIT_ENV_VAR), ("--force-heavy", FORCE_ENV_VAR)])
def test_the_options_are_read_in_any_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, variable: str,
) -> None:
    monkeypatch.delenv(variable, raising=False)
    (tmp_path / "small").mkdir()
    assert cli.main(["survey", flag, str(tmp_path / "small"), "--out", str(tmp_path / "m.json")]) == 0
    assert os.environ[variable] == "1"


def test_a_survey_gives_back_what_it_held_and_leaves_its_times(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = []
    real = memory_reservations.held
    monkeypatch.setattr(memory_reservations, "held", lambda *a, **k: (real(*a, **k), held.extend(_entries())))
    run_survey(repo, out_path=tmp_path / "m.json", max_file_bytes=1000)
    assert [(one["pid"], one["stage"], one["after_mb"]) for one in held] == [(os.getpid(), AFTER, 500)]
    assert _entries() == []
    (line,) = state_path().with_name("finished_runs.jsonl").read_text().splitlines()
    kept = json.loads(line)
    assert kept["finished"] is True and kept["estimate_mb"] == 500 and kept["seconds"] >= 0
    assert kept["checking_seconds"] is None and str(repo) not in line


def test_it_is_given_back_when_the_run_fails(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "hypergumbo_core.analyze.all_analyzers.ensure_discovered", lambda: (_ for _ in ()).throw(KeyError("x")))
    with pytest.raises(KeyError):
        run_all_analyzers(repo)
    assert _entries() == []
    assert json.loads(state_path().with_name("finished_runs.jsonl").read_text())["finished"] is False


def test_the_entry_says_when_the_last_type_checker_has_ended(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backend_selection, "resolved_backend_set", lambda **_: ("scip_python",))
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 9000)
    stages = []
    real = memory_reservations.checkers_done

    def told() -> None:
        stages.append(_entries()[0]["stage"])
        real()
        stages.append(_entries()[0]["stage"])

    monkeypatch.setattr("hypergumbo_core.analyze.all_analyzers.checkers_done", told)
    monkeypatch.setattr("hypergumbo_core.analyze.all_analyzers.TYPE_CHECKERS", frozenset({"python", "ruby"}))
    run_all_analyzers(repo)
    assert stages == [CHECKING, AFTER]
    kept = json.loads(state_path().with_name("finished_runs.jsonl").read_text())
    assert kept["checking_seconds"] is not None and kept["checkers"] == ["scip_python"]
    real()  # nothing is held now


def test_a_run_inside_one_that_has_an_entry_writes_none(repo: Path) -> None:
    _going(os.getppid())
    _ask(repo)  # the outer one's 1,900 MB are not in its way
    assert [one["pid"] for one in _entries()] == [os.getppid()]


@pytest.mark.parametrize("text", ["not json", "[]", '{"runs": [{"pid": 1}]}'])
def test_a_file_that_makes_no_sense_is_replaced(repo: Path, text: str) -> None:
    state_path().parent.mkdir(parents=True)
    state_path().write_text(text)
    _ask(repo)
    assert [one["pid"] for one in _entries()] == [os.getpid()]


def test_a_file_that_cannot_be_used_keeps_no_run_from_starting(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "state").write_text("a file, not a directory")
    run_survey(repo, out_path=tmp_path / "m.json", max_file_bytes=1000)
    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 700)
    with pytest.raises(RunWouldNotFitError):
        _ask(repo)


def test_an_entry_that_cannot_be_removed_is_left(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ask(repo)
    monkeypatch.setattr(memory_reservations, "user_state_update", lambda *_: (_ for _ in ()).throw(OSError()))
    memory_reservations._released(True)
    assert [one["pid"] for one in _entries()] == [os.getpid()]


def test_two_runs_do_not_decide_at_once(tmp_path: Path) -> None:
    file = tmp_path / "state" / "x"

    def change(_text: str) -> str:
        with pytest.raises(TimeoutError, match="is in use"):
            user_state_update(file, lambda _: "theirs", patience_s=0.05)
        return "mine"

    user_state_update(file, change)
    assert file.read_text() == "mine" and file.stat().st_mode & 0o777 == 0o600


class TestForScripts:
    def test_what_the_others_will_still_take(
        self, other: "subprocess.Popen[bytes]", capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert memory_reservations.main(["spoken"]) == 0
        assert capsys.readouterr().out == "0\n"
        assert memory_reservations.main(["hold", str(other.pid), "1500", "a test run"]) == 0
        assert memory_reservations.main(["spoken"]) == 0
        assert 1400 < int(capsys.readouterr().out) < 1500  # it holds the rest already

    def test_whether_a_repository_could_be_surveyed_now(
        self, repo: Path, other: "subprocess.Popen[bytes]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        why, seen = memory_forecast.why_not_now(repo)
        assert why is None and seen is not None and seen.estimate_mb == 500
        _going(other.pid)
        why, _seen = memory_forecast.why_not_now(repo)
        assert why is not None and "In the way: hypergumbo on /elsewhere" in why
        assert [one["pid"] for one in _entries()] == [other.pid]

    def test_a_process_that_has_ended_holds_nothing(self) -> None:
        assert memory_reservations.main(["hold", "999999999", "1500", "x"]) == 1

    def test_anything_else_is_a_usage_error(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert memory_reservations.main(["hold", "me"]) == 2
        assert "usage:" in capsys.readouterr().err


def test_the_state_directory_has_a_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert state_path({}) == Path.home() / ".local" / "state" / "hypergumbo" / "runs.json"
    assert memory_forecast.WAIT_S > 0
