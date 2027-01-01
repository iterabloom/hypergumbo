# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker starts no merge run its machine has no room for, and says when one failed for that."""
# covers: scripts/homelab/hglab/room.py scripts/homelab/hglab/worker.py scripts/lib/autopr-gate.sh
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

from _homelab_harness import Clone, Lab, lab_config, make_lab, worker
from hglab import room
from test_autopr_gate import BRANCH, Gate, gate

CODE: dict[str, str | None] = {"src/app.py": "print('changed')\n"}
MUCH = 10**9        # more MB than any machine has

#: Ends of lines from the run of 2027-01-01 that failed beside the nightly workflow.
MEMORY = ("[pytest:L1714:1113s] FAILED packages/a/tests/test_a.py::test_one[a b] - hypergumbo_core."
          "memory_headroom.MemoryPressureError: Available memory (510 MB) is below the threshold\n")
OTHER = ("[pytest:L1716:1113s] FAILED packages/a/tests/test_b.py::test_two - json.decoder."
         "JSONDecodeError: Expecting value: line 1 column 1 (char 0)\n")
RED = {"steps": {"lint": 0, "pytest": 1}, "exit": 1}


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


@pytest.fixture
def agent(lab: Lab) -> Clone:
    return lab.clone("agent-a")


def _at(clock: str) -> float:
    hours, minutes, seconds = (int(part) for part in clock.split(":"))
    return 20_000 * 86400.0 + hours * 3600 + minutes * 60 + seconds


# ── when there is room ──────────────────────────────────────────────────────

@pytest.mark.parametrize(("clock", "start"), [
    ("05:04:00", ""), ("05:05:00", "05:30"), ("05:19:00", "05:30"), ("05:32:59", "05:30"),
    ("05:33:00", ""), ("23:50:00", "00:10"), ("00:12:00", "00:10"), ("12:00:00", ""),
])
def test_no_run_is_begun_shortly_before_a_scheduled_one(lab: Lab, clock: str, start: str) -> None:
    """05:19 is when the run began that the 05:30 workflow then starved."""
    lab.set(scheduled_starts=["05:30", "00:10"])
    why = room.why_wait(lab.config(), _at(clock))
    assert why == (f"the scheduled run of {start} UTC is about to start on this machine" if start else "")


def _pipelines(lab: Lab, *answers: str) -> None:
    """A stand-in for ``docker ps``: one answer for each look, the last one repeated."""
    script = lab.stubs / "pipelines.py"
    count = lab.stubs / "looks"
    script.write_text(
        "import pathlib, sys\n"
        f"at = pathlib.Path({str(count)!r}); n = int(at.read_text()) if at.exists() else 0\n"
        f"at.write_text(str(n + 1)); answers = {list(answers)!r}\n"
        "said = answers[min(n, len(answers) - 1)]\n"
        "sys.exit(1) if said == 'broken' else sys.stdout.write(said)\n")
    lab.set(pipelines_check=[sys.executable, str(script)])


@pytest.mark.parametrize(("answers", "waits"), [
    (("wp_1\nwp_2\n",), True),
    (("", "wp_3\n"), True),             # between two steps, for a moment, there is none
    (("",), False),
    (("broken",), False),               # Docker does not answer: the run says so itself
])
def test_another_pipeline_on_the_machine_is_waited_for(
        lab: Lab, answers: tuple[str, ...], waits: bool) -> None:
    _pipelines(lab, *answers)
    assert bool(room.why_wait(lab.config())) is waits


def test_a_check_that_cannot_be_started_decides_nothing(lab: Lab) -> None:
    lab.set(pipelines_check=[str(lab.tmp / "no-such-tool")])
    assert room.why_wait(lab.config()) == ""


def test_too_little_memory_is_waited_for(lab: Lab, tmp_path: Path) -> None:
    lab.set(run_memory_mb=MUCH)
    assert "less than the 1000000000 MB" in room.why_wait(lab.config())
    lab.set(run_memory_mb=1)
    assert room.why_wait(lab.config()) == ""
    told = tmp_path / "meminfo"
    told.write_text("MemTotal:       16375000 kB\nMemAvailable:    3510272 kB\n")
    assert room.available_mb(told) == 3428
    told.write_text("nothing\n")
    assert room.available_mb(told) is None and room.available_mb(tmp_path / "gone") is None


def test_the_defaults_ask_all_three_and_a_time_that_is_none_is_refused(lab: Lab) -> None:
    settings: dict[str, Any] = {k: v for k, v in lab.settings.items() if k not in (
        "pipelines_check", "scheduled_starts", "run_memory_mb")}
    config = lab_config.from_dict(settings)
    assert config.pipelines_check[:2] == ("docker", "ps") and config.run_memory_mb == 10_000
    assert config.scheduled_starts == ("01:00", "05:30", "09:00", "21:00")
    with pytest.raises(lab_config.ConfigError, match="'5:30' is not a time of day"):
        lab_config.from_dict({**settings, "scheduled_starts": ["5:30"]})


# ── what waiting is ─────────────────────────────────────────────────────────

def test_a_branch_waits_in_the_queue_and_is_run_when_there_is_room(lab: Lab, agent: Clone) -> None:
    lab.set(run_memory_mb=MUCH)
    tip = agent.work("feat/x", CODE)
    assert [o.state for o in lab.drain()] == ["waiting"]
    since = worker.read_waiting(lab.config())["feat/x"]["since"]
    assert lab.drain() == [], "said once, not at every look"
    assert len(lab.queue()) == 1 and lab.runs() == [] and lab.gate_calls() == []
    assert lab.ref("refs/results/heads/feat/x") == "", "no word its pusher could take for an ending"
    lab.set(run_memory_mb=MUCH + 1)
    assert [o.state for o in lab.drain()] == ["waiting"], "another reason is news"
    assert worker.read_waiting(lab.config())["feat/x"]["since"] == since
    lab.set(run_memory_mb=0)
    assert [o.state for o in lab.drain()] == ["merged"]
    assert lab.dev() == tip and worker.read_waiting(lab.config()) == {} and lab.queue() == []


def test_a_change_that_runs_no_tests_goes_past_a_branch_that_waits(lab: Lab, agent: Clone) -> None:
    lab.set(run_memory_mb=MUCH)
    agent.work("feat/x", CODE)
    notes = lab.clone("agent-b").work("docs/y", {"NOTES.md": "words\n"})
    lab.plan(steps={"lint": 0})
    assert [o.state for o in lab.drain()] == ["waiting", "merged"]
    assert lab.dev() == notes
    lab.set(run_memory_mb=0)
    assert [o.state for o in lab.drain()] == ["stale"], "its pusher rebases, and no run was spent"
    assert worker.read_waiting(lab.config()) == {}


def test_a_newer_tip_waits_in_its_own_name(lab: Lab, agent: Clone) -> None:
    lab.set(run_memory_mb=MUCH)
    agent.work("feat/x", CODE)
    lab.drain()
    newer = agent.commit({"src/app.py": "print('again')\n"}, "more")
    assert agent.push("HEAD:refs/heads/feat/x").returncode == 0
    assert sorted(o.state for o in lab.drain()) == ["superseded", "waiting"]
    assert worker.read_waiting(lab.config())["feat/x"]["tip"] == newer


def test_where_runners_are_asked_first_only_a_run_here_waits(lab: Lab, agent: Clone) -> None:
    lab.set(run_memory_mb=MUCH, claim_wait_seconds=0.1)
    agent.work("feat/x", CODE)
    assert [o.state for o in lab.drain()] == ["waiting"]
    assert lab.ref("refs/jobs/worker/1") == "", "the offer is withdrawn"


def test_nobody_pushes_the_workers_word_and_a_broken_one_is_none(lab: Lab, agent: Clone) -> None:
    assert agent.push("HEAD:refs/waiting/worker").returncode != 0
    config = lab.config()
    for text in ("no json", "[]"):
        blob = worker.gitio.store_blob(config.repo, text)
        worker.gitio.git(config.repo, "update-ref", worker.WAITING_REF, blob)
        assert worker.read_waiting(config) == {}


# ── a run that failed for want of memory ────────────────────────────────────

def test_failures_that_are_all_for_memory_are_the_machines(lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    lab.plan(**RED, log=MEMORY + MEMORY + MEMORY.replace("test_one", "test_three"))
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "machine-failure" and lab.dev() == before
    assert "all 2 tests that failed stopped because the machine was short of memory" in outcome.detail
    assert lab.result("feat/x")["state"] == "machine-failure"


@pytest.mark.parametrize(("plan", "log", "said"), [
    (RED, MEMORY + OTHER, "1 of the 2 tests that failed"),
    ({"steps": {"lint": 2, "pytest": 1}, "exit": 1}, MEMORY, "1 of the 1 tests that failed"),
])
def test_any_other_failure_is_still_a_red_which_says_so(
        lab: Lab, agent: Clone, plan: dict[str, Any], log: str, said: str) -> None:
    lab.plan(**plan, log=log)
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red" and said in outcome.detail and "pytest: exit 1" in outcome.detail


def test_a_red_with_no_word_of_memory_says_nothing_of_it(lab: Lab, agent: Clone) -> None:
    lab.plan(**RED, log=OTHER + "FAILED t.py::test_MemoryPressureError - assert 1 == 2\n")
    agent.work("feat/x", CODE)
    (outcome,) = lab.drain()
    assert outcome.state == "red" and "memory" not in outcome.detail


# ── what auto-pr makes of it ────────────────────────────────────────────────

def test_auto_pr_says_why_it_waits_and_does_not_count_the_time(gate: Gate) -> None:  # noqa: F811
    gate.lab.set(run_memory_mb=MUCH)
    tip = gate.change(CODE)
    held: list[float] = []

    def room_after_a_while(g: Gate) -> None:
        g.lab.drain()
        if not held and worker.read_waiting(g.lab.config()):
            held.append(time.monotonic())
        elif held and time.monotonic() - held[0] > 8:       # longer than the run's own time
            g.lab.set(run_memory_mb=0)

    done = gate.run(during=room_after_a_while, timeout="5")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "The worker holds it back: this machine has less than" in done.stdout
    assert gate.lab.dev() == tip and gate.state() == "merged"


def test_auto_pr_holds_out_only_so_long(gate: Gate) -> None:  # noqa: F811
    gate.lab.set(run_memory_mb=MUCH)
    gate.change(CODE, branch=BRANCH)
    done = gate.run(timeout="2", env={"AUTOPR_GATE_MAX_HELD": "2"})
    assert done.returncode == 2 and gate.state() == "gate_timeout"
    assert len(gate.lab.queue()) == 1
