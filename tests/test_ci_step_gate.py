# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/ci-step-gate``: a memory-hungry CI step starts beside the others
where the machine has room, and after them where it has not.

The rule is run, not read: memory comes from files the test writes (a
``/proc/meminfo``, a cgroup directory), the other steps' markers are files in
a temporary directory, and the clock is a counter the fake ``sleep`` moves.
Every reading test has its control beside it (the same machine one GB short,
the same wait with one marker missing).

Not pinned here: that Woodpecker shares ``.git/`` between the steps of one
workflow, or that an EXIT trap set by a step's first command fires when the
step fails (both are the runner's; the wiring test in
``test_check_test_only_reachability_ci_wiring.py`` pins what the workflow
file asks for).
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
from typing import Any, Callable, List, Optional

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ci-step-gate"
GB = 1024 ** 3


def _load() -> Any:
    loader = importlib.machinery.SourceFileLoader("ci_step_gate", str(SCRIPT))
    spec = importlib.util.spec_from_loader("ci_step_gate", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


gate = _load()


def _meminfo(root: Path, total_gb: float, available_gb: float) -> Path:
    proc = root / "proc"
    proc.mkdir(parents=True, exist_ok=True)
    (proc / "meminfo").write_text(
        f"MemTotal:       {int(total_gb * GB / 1024)} kB\n"
        "MemFree:          123456 kB\n"
        f"MemAvailable:   {int(available_gb * GB / 1024)} kB\n"
        "HugePages_Total:       0\n")
    return proc


class TestMemoryIsRead:
    def test_a_machine_with_no_cgroup_limit(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        seen = gate.read_memory(proc, tmp_path / "cgroup")
        assert (round(seen.total), round(seen.available)) == (56, 50)

    def test_cgroup_v2_max_is_no_limit(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "memory.max").write_text("max\n")
        (cgroup / "memory.current").write_text(str(3 * GB))
        seen = gate.read_memory(proc, cgroup)
        assert (round(seen.total), round(seen.available)) == (56, 50)

    def test_a_cgroup_v2_limit_lowers_both(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "memory.max").write_text(str(16 * GB))
        (cgroup / "memory.current").write_text(str(4 * GB))
        seen = gate.read_memory(proc, cgroup)
        assert (round(seen.total), round(seen.available)) == (16, 12)

    def test_a_cgroup_v1_limit(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        memory = tmp_path / "cgroup" / "memory"
        memory.mkdir(parents=True)
        (memory / "memory.limit_in_bytes").write_text(str(20 * GB))
        (memory / "memory.usage_in_bytes").write_text(str(5 * GB))
        seen = gate.read_memory(proc, tmp_path / "cgroup")
        assert (round(seen.total), round(seen.available)) == (20, 15)

    def test_cgroup_v1_s_very_large_number_is_no_limit(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        memory = tmp_path / "cgroup" / "memory"
        memory.mkdir(parents=True)
        (memory / "memory.limit_in_bytes").write_text("9223372036854771712\n")
        (memory / "memory.usage_in_bytes").write_text(str(5 * GB))
        seen = gate.read_memory(proc, tmp_path / "cgroup")
        assert (round(seen.total), round(seen.available)) == (56, 50)

    def test_a_limit_with_more_in_use_than_the_limit_leaves_nothing(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "memory.max").write_text(str(8 * GB))
        (cgroup / "memory.current").write_text(str(9 * GB))
        assert gate.read_memory(proc, cgroup).available == 0

    def test_a_limit_whose_usage_file_is_absent_counts_nothing_as_used(self, tmp_path: Path) -> None:
        proc = _meminfo(tmp_path, 56, 50)
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "memory.max").write_text(str(16 * GB))
        assert round(gate.read_memory(proc, cgroup).available) == 16

    def test_a_machine_whose_meminfo_cannot_be_read_has_nothing_free(self, tmp_path: Path) -> None:
        """The step then waits, which is the safe way to be wrong."""
        seen = gate.read_memory(tmp_path / "absent", tmp_path / "cgroup")
        assert (seen.total, seen.available) == (0, 0)

    def test_a_limit_stands_in_for_a_total_that_cannot_be_read(self, tmp_path: Path) -> None:
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "memory.max").write_text(str(16 * GB))
        seen = gate.read_memory(tmp_path / "absent", cgroup)
        assert (round(seen.total), seen.available) == (16, 0)

    def test_a_line_that_is_no_number_is_skipped(self, tmp_path: Path) -> None:
        proc = tmp_path / "proc"
        proc.mkdir()
        (proc / "meminfo").write_text("MemTotal: lots\nMemAvailable:  2097152 kB\nNoColon\n")
        seen = gate.read_memory(proc, tmp_path / "cgroup")
        assert (seen.total, round(seen.available)) == (0, 2)


class _Clock:
    """A clock the fake sleep moves; ``on_sleep`` runs after each sleep."""

    def __init__(self, on_sleep: Optional[Callable[[float], None]] = None) -> None:
        self.now = 0.0
        self.slept: List[float] = []
        self._on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self._on_sleep is not None:
            self._on_sleep(self.now)


def _wait(directory: Path, readings: List[Any], clock: _Clock, **kwargs: Any) -> tuple[int, List[str]]:
    said: List[str] = []
    left = list(readings)

    def memory() -> Any:
        return left.pop(0) if len(left) > 1 else left[0]

    rc = gate.wait(
        ["tests", "claims"], directory, memory=memory, clock=clock, sleep=clock.sleep,
        say=said.append, poll_sec=15, timeout_sec=3600, **kwargs)
    return rc, said


class TestTheStepStartsAtOnceWhereThereIsRoom:
    def test_a_large_machine(self, tmp_path: Path) -> None:
        clock = _Clock()
        rc, said = _wait(tmp_path, [gate.Memory(56, 50)], clock)
        assert rc == 0 and clock.slept == []
        assert said == [
            "ci-step-gate: enough memory: running in parallel "
            "(total 56.0 GB, available 50.0 GB; needs 46 GB of each)"]

    @pytest.mark.parametrize("seen", [
        (56, 45.9),      # a large machine with another workflow's memory in use
        (45.9, 45.9),    # a machine one step too small
        (16, 14),        # ci-runner
    ])
    def test_short_of_the_threshold_in_total_or_in_what_is_free_it_waits(
        self, tmp_path: Path, seen: tuple[float, float],
    ) -> None:
        (tmp_path / "tests").write_text("done\n")
        (tmp_path / "claims").write_text("done\n")
        rc, said = _wait(tmp_path, [gate.Memory(*seen)], _Clock())
        assert rc == 0
        assert said[0].startswith("ci-step-gate: waiting for tests and claims (total ")
        assert said[1] == "ci-step-gate: tests and claims finished after 0 s; starting"

    def test_the_threshold_is_the_one_asked_for(self, tmp_path: Path) -> None:
        rc, said = _wait(tmp_path, [gate.Memory(16, 14)], _Clock(), parallel_gb=14)
        assert rc == 0 and "running in parallel" in said[0]


class TestTheWait:
    def test_it_ends_when_the_last_marker_appears(self, tmp_path: Path) -> None:
        def finish(now: float) -> None:
            if now >= 30:
                (tmp_path / "tests").write_text("done\n")
            if now >= 60:
                (tmp_path / "claims").write_text("done\n")

        clock = _Clock(finish)
        rc, said = _wait(tmp_path, [gate.Memory(16, 14)], clock)
        assert rc == 0 and clock.slept == [15, 15, 15, 15]
        assert said[-1] == "ci-step-gate: tests and claims finished after 60 s; starting"

    def test_one_marker_is_not_enough(self, tmp_path: Path) -> None:
        """Control: ``tests`` is done from the start, ``claims`` never is."""
        (tmp_path / "tests").write_text("done\n")
        clock = _Clock()
        rc, said = _wait(tmp_path, [gate.Memory(16, 14), gate.Memory(16, 13)], clock)
        assert clock.now == 3600 and len(clock.slept) == 240
        assert rc == 0
        assert said[-1] == (
            f"ci-step-gate: no marker after 3600 s from claims ({tmp_path / 'claims'}); "
            "a step that was killed or cancelled writes none. There is room for this step "
            "alone (total 16.0 GB, available 13.0 GB; needs 12 GB): starting")

    def test_a_timeout_with_no_room_fails_and_names_the_missing_markers(self, tmp_path: Path) -> None:
        rc, said = _wait(tmp_path, [gate.Memory(16, 14), gate.Memory(16, 11.9)], _Clock())
        assert rc == 1
        assert said[-1] == (
            f"ci-step-gate: no marker after 3600 s from tests, claims "
            f"({tmp_path / 'tests'}, {tmp_path / 'claims'}); a step that was killed or "
            "cancelled writes none. Memory is short for this step alone "
            "(total 16.0 GB, available 11.9 GB; needs 12 GB): not starting")

    def test_memory_is_read_again_after_the_wait(self, tmp_path: Path) -> None:
        """What was free at the start says nothing about what is free an
        hour later: the second reading decides."""
        rc_room, _ = _wait(tmp_path, [gate.Memory(16, 2), gate.Memory(16, 14)], _Clock())
        rc_none, _ = _wait(tmp_path, [gate.Memory(16, 14), gate.Memory(16, 2)], _Clock())
        assert (rc_room, rc_none) == (0, 1)


class TestNothingToWaitFor:
    def test_the_steps_never_start_when_what_they_depend_on_did_not_pass(self, tmp_path: Path) -> None:
        clock = _Clock()
        rc, said = _wait(tmp_path, [gate.Memory(16, 14)], clock,
                         prerequisite=tmp_path / "build-grammars.passed")
        assert rc == 0 and clock.slept == []
        assert said == [
            "ci-step-gate: build-grammars.passed is absent, so tests and claims will not run: "
            "not waiting for them. There is room for this step alone "
            "(total 16.0 GB, available 14.0 GB; needs 12 GB): starting"]

    def test_and_with_no_room_it_does_not_start(self, tmp_path: Path) -> None:
        rc, said = _wait(tmp_path, [gate.Memory(16, 3)], _Clock(),
                         prerequisite=tmp_path / "build-grammars.passed")
        assert rc == 1 and said[-1].endswith("needs 12 GB): not starting")

    def test_a_prerequisite_that_passed_changes_nothing(self, tmp_path: Path) -> None:
        """Control: the mark is there, so the markers are waited for."""
        (tmp_path / "build-grammars.passed").write_text("")
        (tmp_path / "tests").write_text("done\n")
        (tmp_path / "claims").write_text("done\n")
        rc, said = _wait(tmp_path, [gate.Memory(16, 14)], _Clock(),
                         prerequisite=tmp_path / "build-grammars.passed")
        assert rc == 0 and said[0].startswith("ci-step-gate: waiting for tests and claims")


class TestTheCommandLine:
    def test_done_writes_the_marker_of_this_pipeline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("CI_WORKSPACE", str(tmp_path))
        monkeypatch.setenv("CI_PIPELINE_NUMBER", "8198")
        assert gate.main(["done", "test-all-packages"]) == 0
        marker = tmp_path / ".git" / "ci-step-done" / "8198" / "test-all-packages"
        assert marker.read_text() == "done\n"
        assert capsys.readouterr().out == f"ci-step-gate: test-all-packages finished: {marker}\n"

    def test_outside_ci_the_marker_goes_under_the_working_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("CI_WORKSPACE", raising=False)
        monkeypatch.delenv("CI_PIPELINE_NUMBER", raising=False)
        monkeypatch.chdir(tmp_path)
        assert gate.main(["done", "x"]) == 0
        assert (tmp_path / ".git" / "ci-step-done" / "0" / "x").is_file()

    def test_another_pipeline_s_markers_are_not_this_one_s(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A reused workspace: pipeline 1's markers do not end pipeline 2's wait."""
        monkeypatch.setenv("CI_WORKSPACE", str(tmp_path))
        monkeypatch.setenv("CI_PIPELINE_NUMBER", "1")
        gate.main(["done", "a"])
        monkeypatch.setenv("CI_PIPELINE_NUMBER", "2")
        assert gate.marker_dir() == tmp_path / ".git" / "ci-step-done" / "2"
        assert not (gate.marker_dir() / "a").exists()

    def test_wait_reads_the_markers_and_the_prerequisite_s_mark(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Through ``main``: this pipeline's marker directory, and the mark
        ``publish-scheduled-verdict mark build-grammars`` leaves beside it."""
        monkeypatch.setenv("CI_WORKSPACE", str(tmp_path))
        monkeypatch.setenv("CI_PIPELINE_NUMBER", "5")
        monkeypatch.setattr(gate, "read_memory", lambda: gate.Memory(16, 14))
        asked: dict[str, Any] = {}
        real_wait = gate.wait

        def recording(steps: Any, directory: Path, **kwargs: Any) -> int:
            asked.update(kwargs, steps=steps, directory=directory)
            return real_wait(steps, directory, **{**kwargs, "memory": gate.read_memory})

        monkeypatch.setattr(gate, "wait", recording)
        rc = gate.main(["wait", "--for", "a", "--for", "b", "--after", "build-grammars",
                        "--timeout", "0", "--poll", "0"])
        assert rc == 0
        assert asked["steps"] == ["a", "b"]
        assert asked["directory"] == tmp_path / ".git" / "ci-step-done" / "5"
        assert asked["prerequisite"] == tmp_path / ".git" / "scheduled-verdict" / "build-grammars.passed"
        assert "build-grammars.passed is absent" in capsys.readouterr().out

    def test_wait_without_after_has_no_prerequisite(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("CI_WORKSPACE", str(tmp_path))
        asked: dict[str, Any] = {}
        monkeypatch.setattr(gate, "wait", lambda steps, directory, **kw: asked.update(kw) or 0)
        assert gate.main(["wait", "--for", "a"]) == 0
        assert asked["prerequisite"] is None
        assert (asked["parallel_gb"], asked["alone_gb"], asked["timeout_sec"], asked["poll_sec"]) == (
            46.0, 12.0, 3600.0, 15.0)
