# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/lib/prepr_gate.py``, the test gate's Python side.

A survey tree waits at the turnstile and holds ``runs`` while it is analysed; a graph
rebuild asks whether a pre-PR run is going and does not start. Every case makes its own
``git init`` repository, so the gate it holds or reads is that repository's: the real
repository's gate is never touched. A pre-PR run is stood in for by this process holding
``gate`` exclusive, or, where the holder must be a process the kernel names, by a shell
that takes it with ``flock`` and writes the state file as prepr does.
"""
# covers: scripts/lib/prepr_gate.py, scripts/measure-arms
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator

import pytest

_LIB = Path(__file__).resolve().parent.parent / "scripts" / "lib"
sys.path.insert(0, str(_LIB))
import prepr_gate  # noqa: E402  (after the path)

# The script loaded as a module, and its survey fixture (used by name below).
from test_measure_arms import ma, survey_setup  # noqa: E402


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _gate(repo: Path) -> Path:
    directory = repo / ".git" / "hypergumbo-test-gate"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "gate").touch()
    return directory


@pytest.fixture
def no_seams(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HG_TEST_GATE_GIVE_UP", "HG_TEST_GATE_NOTE_EVERY"):
        monkeypatch.delenv(name, raising=False)


class _Held:
    """``gate`` held exclusive by this process until ``release``."""

    def __init__(self, directory: Path) -> None:
        self.fd = os.open(directory / "gate", os.O_RDWR)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def release(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


@pytest.fixture
def holder(tmp_path: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A shell in ``repo`` that holds the gate as prepr does (``flock`` on its own
    descriptor) and has written the state file naming itself."""
    repo = _repo(tmp_path)
    directory = _gate(repo)
    ready = tmp_path / "ready"
    script = (f'exec 7<>"{directory}/gate"; flock -x 7; '
              f'printf "pid=%s\\ncheckout=%s\\nsince=1\\nstep=final checks\\nstep_since=1\\n" '
              f'$$ "$PWD" > "{directory}/state"; touch "{ready}"; sleep 120')
    proc = subprocess.Popen(["bash", "-c", script], cwd=repo)
    deadline = time.monotonic() + 30
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    yield proc
    proc.kill()
    proc.wait()


def test_no_repository_no_gate_and_the_run_says_so(tmp_path: Path, no_seams: None) -> None:
    assert prepr_gate.gate_dir(tmp_path) is None
    said: list[str] = []
    assert prepr_gate.pass_gate(tmp_path, "x", say=said.append) is None
    assert said == [f"x: {tmp_path} is in no git repository: this waits for no pre-PR run"]
    assert prepr_gate.pre_pr_run(tmp_path) is None


def test_the_gate_is_the_checkouts_whatever_git_dir_says(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git hook sets GIT_DIR (and its kin) for what it runs: the gate is still the one of
    the checkout the run is about."""
    repo = _repo(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    subprocess.run(["git", "init", "-q", str(elsewhere)], check=True)
    for name in ("GIT_DIR", "GIT_COMMON_DIR"):
        monkeypatch.setenv(name, str(elsewhere / ".git"))
    assert prepr_gate.gate_dir(repo) == (repo / ".git" / "hypergumbo-test-gate").resolve()


@pytest.mark.parametrize("name, value", [("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_PARAMETERS", "'x")])
def test_a_variable_that_breaks_git_does_not_hide_the_gate(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setenv(name, value)
    assert prepr_gate.gate_dir(repo) == (repo / ".git" / "hypergumbo-test-gate").resolve()


def test_a_git_that_fails_otherwise_refuses_with_its_message(tmp_path: Path, no_seams: None) -> None:
    repo = _repo(tmp_path)
    (repo / ".git" / "config").write_text("[core\ngarbage\n")
    with pytest.raises(prepr_gate.GitFailed, match="bad config line 1"):
        prepr_gate.pass_gate(repo, "survey")
    assert prepr_gate.pre_pr_run(repo) is None, "a rebuild's own git calls fail and say so"


# A process that holds `runs` and starts this file's probe through subprocess (which closes
# descriptors): the probe asks in_a_run, as a survey started inside an admitted run would.
IN_A_RUN = """exec 7>>"$1"; flock -s 7; shift
exec python3 -c 'import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)' "$@"
"""
PROBE = ("import sys; sys.path.insert(0, sys.argv[1]); import prepr_gate; from pathlib import Path; "
         "sys.exit(0 if prepr_gate.in_a_run(Path(sys.argv[2])) else 1)")


def test_a_process_above_that_holds_runs_is_seen(tmp_path: Path) -> None:
    runs, other = tmp_path / "runs", tmp_path / "other-runs"
    runs.touch()
    other.touch()
    for held, asked, want in ((runs, runs, 0), (other, runs, 1)):
        done = subprocess.run(["bash", "-c", IN_A_RUN, "x", str(held), sys.executable, "-c", PROBE,
                               str(_LIB), str(asked)], capture_output=True, text=True, timeout=60)
        assert done.returncode == want, (held, done.stderr)
    assert not prepr_gate.in_a_run(runs), "nothing above this test holds it"


def test_a_survey_inside_an_admitted_run_does_not_wait(
        tmp_path: Path, no_seams: None, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    held = _Held(_gate(repo))
    monkeypatch.setattr(prepr_gate, "in_a_run", lambda runs: True)
    monkeypatch.setenv("HG_TEST_GATE_GIVE_UP", "2")
    said: list[str] = []
    try:
        assert prepr_gate.pass_gate(repo, "survey", say=said.append, sleep=lambda s: None) is None
    finally:
        held.release()
    assert not said


def test_with_no_pre_pr_run_a_run_passes_at_once_and_holds_runs_shared(
        tmp_path: Path, no_seams: None) -> None:
    repo = _repo(tmp_path)
    said: list[str] = []
    runs = prepr_gate.pass_gate(repo, "survey", say=said.append)
    assert runs is not None and not said
    try:
        probe = os.open(repo / ".git" / "hypergumbo-test-gate" / "runs", os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the barrier would wait
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)  # another run would not
        os.close(probe)
        gate = os.open(repo / ".git" / "hypergumbo-test-gate" / "gate", os.O_RDWR)
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the gate itself was let go
        os.close(gate)
    finally:
        os.close(runs)
    assert prepr_gate.pre_pr_run(repo) is None


def test_a_run_waits_says_why_and_gives_up_at_its_bound(
        tmp_path: Path, no_seams: None, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    held = _Held(_gate(repo))
    monkeypatch.setenv("HG_TEST_GATE_GIVE_UP", "10")
    clock = iter(range(0, 100, 3))
    said: list[str] = []
    try:
        with pytest.raises(prepr_gate.GaveUp, match="GAVE UP after 10 s: a pre-PR run of this repository"):
            prepr_gate.pass_gate(repo, "survey (t)", say=said.append, sleep=lambda s: None,
                                 clock=lambda: float(next(clock)))
    finally:
        held.release()
    assert len(said) == 1 and said[0].startswith("survey (t): WAITING: a pre-PR run of this "
                                                 "repository has the machine"), said
    assert "in the background" in said[0] and "(exit 75)" in said[0]


def test_a_run_starts_when_the_pre_pr_run_ends(tmp_path: Path, no_seams: None) -> None:
    repo = _repo(tmp_path)
    held = _Held(_gate(repo))
    said: list[str] = []
    polls = []

    def sleep(_s: float) -> None:
        polls.append(1)
        if len(polls) == 3:
            held.release()

    runs = prepr_gate.pass_gate(repo, "survey", say=said.append, sleep=sleep)
    assert runs is not None
    os.close(runs)
    assert len(polls) == 3 and said[-1].startswith("survey: the pre-PR run ended; waited"), said


def test_the_state_is_shown_only_when_its_pid_holds_the_gate(
        tmp_path: Path, holder: subprocess.Popen[bytes]) -> None:
    repo = tmp_path / "repo"
    directory = repo / ".git" / "hypergumbo-test-gate"
    assert prepr_gate.pre_pr_run(repo) == (
        f'the pre-PR run of {repo} (pid {holder.pid}, at "final checks")')
    state = (directory / "state").read_text()
    (directory / "state").write_text(state.replace(f"pid={holder.pid}", f"pid={os.getpid()}"))
    assert prepr_gate.pre_pr_run(repo) == "a pre-PR run of this repository", (
        "a state file naming a process that does not hold the gate is not believed")


def test_the_holder_is_found_where_stat_and_the_lock_table_disagree_on_the_device(
        tmp_path: Path, holder: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch) -> None:
    """On overlayfs (CI's containers) and btrfs the device /proc/locks prints is not the one
    stat gives: a holder matched by those numbers is never found there."""
    monkeypatch.setattr(os, "major", lambda dev: 0xABC)
    monkeypatch.setattr(os, "minor", lambda dev: 0xDE)
    assert prepr_gate.pre_pr_run(tmp_path / "repo") == (
        f'the pre-PR run of {tmp_path / "repo"} (pid {holder.pid}, at "final checks")')


def test_a_survey_behind_a_refused_pre_pr_run_says_it_gave_way(
        tmp_path: Path, no_seams: None) -> None:
    repo = _repo(tmp_path)
    directory = _gate(repo)
    go, ready = tmp_path / "go", tmp_path / "ready"
    state = 'printf "pid=%s\\ncheckout=%s\\nsince=1\\nstep={}\\nstep_since=1\\n" $$ "$PWD" > "{}"'
    script = (f'exec 7<>"{directory}/gate"; flock -x 7; '
              + state.format("waiting", directory / "state") + f'; touch "{ready}"; '
              + f'until [ -e "{go}" ]; do sleep 0.05; done; '
              + state.format("gave way", directory / "state"))
    proc = subprocess.Popen(["bash", "-c", script], cwd=repo)
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        said: list[str] = []

        def sleep(_s: float) -> None:
            go.touch()
            proc.wait(timeout=30)

        runs = prepr_gate.pass_gate(repo, "survey", say=said.append, sleep=sleep)
        assert runs is not None
        os.close(runs)
    finally:
        proc.kill()
        proc.wait()
    assert said[-1].startswith("survey: the pre-PR run gave way (REFUSED at its start"), said


@pytest.mark.parametrize("value", ["0", "-1", "2.5", "soon"])
def test_a_bound_is_a_positive_whole_number_of_seconds(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("HG_TEST_GATE_GIVE_UP", value)
    with pytest.raises(ValueError, match="a positive whole number of seconds"):
        prepr_gate.pass_gate(_repo(tmp_path), "x")


# --- measure-arms survey --------------------------------------------------------------------

# The stand-in analysis says whether it holds the runs file open itself (inherited).
FAKE_SURVEY_PROBE = """
import json, os, sys
out = sys.argv[sys.argv.index('--out') + 1]
mine = []
for n in os.listdir('/proc/self/fd'):
    try:
        mine.append(os.readlink(f'/proc/self/fd/{n}'))
    except OSError:  # the listing's own descriptor, closed by now
        pass
open(os.environ['PROBE_OUT'], 'w').write(str(os.environ['RUNS_FILE'] in mine))
open(out, 'w').write(json.dumps({'nodes': [], 'edges': []}))
"""


def test_a_survey_tree_holds_runs_while_it_is_analysed(
        survey_setup: dict,  # noqa: F811
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_seams: None) -> None:
    """The analysis inherits the lock (pass_fds): the pre-PR run's barrier waits for the tree,
    even when the survey process itself is gone."""
    root = survey_setup["root"]
    probe = tmp_path / "probe.txt"
    monkeypatch.setenv("RUNS_FILE", str(prepr_gate.gate_dir(root) / "runs"))
    monkeypatch.setenv("PROBE_OUT", str(probe))
    prepr_gate.gate_dir(root).mkdir(parents=True, exist_ok=True)
    (prepr_gate.gate_dir(root) / "runs").touch()
    monkeypatch.setattr(ma, "survey_command", lambda python, path, out: [
        sys.executable, "-c", FAKE_SURVEY_PROBE, "--out", str(out)])
    assert ma.run_survey(survey_setup["trees"], survey_setup["out"], root=root,
                         wait=survey_setup["wait"]) == 0
    assert probe.read_text() == "True", "the tree's analysis did not inherit the runs lock"
    fd = os.open(prepr_gate.gate_dir(root) / "runs", os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # let go once the tree was done
    os.close(fd)


def test_a_survey_behind_a_pre_pr_run_gives_up_with_exit_75(
        survey_setup: dict,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        no_seams: None) -> None:
    root = survey_setup["root"]
    held = _Held(_gate(root))
    monkeypatch.setenv("HG_TEST_GATE_GIVE_UP", "1")
    monkeypatch.setattr(ma, "checkout_root", lambda: root)
    try:
        rc = ma.main(["survey", str(survey_setup["trees"]), str(survey_setup["out"])])
    finally:
        held.release()
    out = capsys.readouterr()
    assert rc == 75, out
    assert "measure-arms survey (one): WAITING: a pre-PR run of this repository" in out.err
    assert "WAITING" not in out.out
    assert "measure-arms survey (one): GAVE UP after 1 s" in out.err
    assert not survey_setup["calls"], "the tree was analysed"


def test_a_bad_bound_refuses_the_survey(
        survey_setup: dict,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("HG_TEST_GATE_GIVE_UP", "0")
    monkeypatch.setattr(ma, "checkout_root", lambda: survey_setup["root"])
    assert ma.main(["survey", str(survey_setup["trees"]), str(survey_setup["out"])]) == 2
    assert "a positive whole number of seconds" in capsys.readouterr().err
