# SPDX-License-Identifier: AGPL-3.0-or-later
"""The test gate, end to end: a pre-PR run announces itself and the runs of other worktrees wait.

``scripts/lib/test-gate.sh`` holds the mechanism and says why (two locks, a turnstile, the
holder read from the kernel). Every case here runs the shipped scripts for real, in a
scratch repository made by ``git init`` with linked worktrees of its own, so the gate a case
takes is in that repository's git directory: the real repository's gate is never touched
(one case pins that: a gate held in one scratch repository holds nothing in another).

THE BED. The main checkout of the scratch repository holds the real ``prepr``, the real
helper and the real ``smart-test``, committed, so each linked worktree runs the real
scripts. In the main checkout only, ``scripts/smart-test`` is then overwritten (not
committed) by ``test_prepr``'s stand-in, extended so that its self-selected call (no
arguments) can say it has started, start the real smart-test as a step of its own, leave a
sleeper behind, and wait for a release file. So the pre-PR run's step 3 lasts exactly as
long as a case wants, and a case synchronises on files the stand-ins write, never on a
fixed sleep beating a loaded machine. Bounds are the scripts' own seams
(``HG_TEST_GATE_GIVE_UP``, ``PREPR_START_WAIT``).

THE PROBE TEST that the real smart-test runs in a worktree, ``tests/test_mark.py``, writes
the last line of the pre-PR run's summary as it saw it when it ran: ``DONE`` means it ran
after the pre-PR run had ended.

One section per close condition of the item (WI-ruvab): (1) a run in a linked worktree
waits and says why; (2) a pre-PR run waits for the runs already going, with no
ten-minute window, and is not held by a run queued behind it; (3) the pre-PR run's own
steps and ``smart-test --manifest`` (auto-pr's run) are not delayed, nor is anything in
another repository; (4) a SIGKILLed pre-PR run leaves the gate free; (5) the multi-package
playbook and AGENTS.md say what waits (prepr's help is pinned in ``test_prepr.py``).
"""
# covers: scripts/prepr, scripts/lib/test-gate.sh, scripts/smart-test, scripts/typed-self-map, scripts/check-package-coverage, AGENTS.md, .agent/agent_playbooks_protocols_sops_skills/multi-package-worktree-playbook.md
from __future__ import annotations

import fcntl
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import pytest

from test_prepr import STUB, TOOLS
from test_smart_test_zero_collect import _environment

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"

# test_prepr's stand-in, and for the self-selected call what a case asks of it.
MAIN_STUB = STUB.replace('echo "✅ stub green"\n', r'''if [ "$name" = smart-test ] && [ $# -eq 0 ]; then
  [ -z "${SELF_SLEEPER:-}" ] || { sleep 300 & echo $! > "$SELF_SLEEPER"; }
  [ -z "${SELF_STARTED:-}" ] || echo $$ > "$SELF_STARTED"
  if [ -n "${SELF_REAL:-}" ]; then
    "$SELF_REAL" tests/test_mark.py -n0 -p no:cacheprovider --no-select-shadow --no-select-union \
      > "$SELF_REAL_LOG" 2>&1 || { echo "❌ the real run failed"; exit 1; }
  fi
  if [ -n "${SELF_RELEASE:-}" ]; then
    i=0; while [ ! -e "$SELF_RELEASE" ] && [ $i -lt 1800 ]; do sleep 0.1; i=$((i + 1)); done
  fi
fi
echo "✅ stub green"
''')

MARK_TEST = '''import os
from pathlib import Path


def test_mark():
    summary = Path(os.environ["GATE_TEST_SUMMARY"])
    lines = summary.read_text().splitlines() if summary.exists() else []
    Path(os.environ["GATE_TEST_MARK"]).write_text(lines[-1] if lines else "no summary")
'''

HOLD_TEST = '''import os
import time
from pathlib import Path


def test_hold():
    Path(os.environ["GATE_TEST_HELD"]).write_text(str(os.getpid()))
    deadline = time.monotonic() + 180
    while not Path(os.environ["GATE_TEST_LET_GO"]).exists() and time.monotonic() < deadline:
        time.sleep(0.1)
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def _until(condition: Callable[[], object], seconds: float = 120) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


def _gone_or_zombie(pid: int, proc: Path = Path("/proc")) -> bool:
    """Has the process ended? Its directory is gone, or its state is `Z` (ended, not yet
    reaped). The directory can vanish between the look and the read (the process is reaped
    in that instant): that is "gone", the answer the caller waits for, not an error."""
    try:
        stat = (proc / str(pid) / "stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True
    return stat.rsplit(")", 1)[1].split()[0] == "Z"


def test_a_process_reaped_between_the_look_and_the_read_counts_as_gone(tmp_path: Path) -> None:
    """The state the three waits below can meet: `/proc/<pid>` is still listed and its `stat`
    is already unreadable. Reading it raised FileNotFoundError and failed the test that was
    waiting for exactly that end (seen once in a loaded run)."""
    (tmp_path / "7").mkdir()                       # listed, `stat` gone: reaped mid-look
    assert _gone_or_zombie(7, tmp_path)
    assert _gone_or_zombie(8, tmp_path)            # not listed at all
    (tmp_path / "9").mkdir()
    (tmp_path / "9" / "stat").write_text("9 (sleep (x)) Z 1 9 9 0 -1 4194304\n")
    assert _gone_or_zombie(9, tmp_path)            # ended, not reaped; a `)` in the name
    (tmp_path / "10").mkdir()
    (tmp_path / "10" / "stat").write_text("10 (sleep) S 1 10 10 0 -1 4194304\n")
    assert not _gone_or_zombie(10, tmp_path)       # control: alive
    assert not _gone_or_zombie(os.getpid())        # control: the real /proc, this process


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class Bed:
    """A scratch repository with the real scripts, its main checkout and linked worktrees."""

    def __init__(self, tmp_path: Path, worktrees: int = 1) -> None:
        self.tmp = tmp_path
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.main = tmp_path / "main"
        self.logs = tmp_path / "logs"
        self.calls = tmp_path / "calls.txt"
        self.calls.write_text("")
        self.started: list[subprocess.Popen[bytes]] = []
        self.sleepers: list[int] = []
        main = self.main
        (main / "scripts" / "lib").mkdir(parents=True)
        for name in ("prepr", "smart-test", "typed-self-map", "check-package-coverage"):
            shutil.copy2(SCRIPTS / name, main / "scripts" / name)
        shutil.copy2(SCRIPTS / "lib" / "test-gate.sh", main / "scripts" / "lib" / "test-gate.sh")
        shutil.copy2(REPO / ".coveragerc.no-embeddings", main)
        _executable(main / "scripts" / "check-mypy-ratchet", "#!/usr/bin/env bash\nexit 0\n")
        for name in TOOLS:
            if name not in ("typed-self-map", "check-package-coverage"):
                _executable(main / "scripts" / name, STUB)
        (main / "tests").mkdir()
        (main / "tests" / "test_mark.py").write_text(MARK_TEST)
        (main / "tests" / "test_hold.py").write_text(HOLD_TEST)
        (main / ".ci").mkdir()
        (main / ".ci" / "affected-tests.txt").write_text("# Mode: old\n")
        (main / "README.md").write_text("x\n")
        (main / "packages").mkdir()  # typed-self-map reads it before anything else
        (main / "packages" / "README").write_text("x\n")
        _git(main, "init", "-q", "-b", "feature")
        _git(main, "config", "user.name", "t")
        _git(main, "config", "user.email", "t@example.invalid")
        _git(main, "add", "-A")
        _git(main, "commit", "-q", "-m", "base")
        _git(main, "update-ref", "refs/remotes/origin/dev", "HEAD")
        self.worktrees = []
        for n in range(worktrees):
            wt = tmp_path / f"wt{n}"
            _git(main, "worktree", "add", "-q", str(wt), "-b", f"other{n}")
            self.worktrees.append(wt)
        # The main checkout's steps are the stand-ins; the real script stays beside them.
        shutil.copy2(main / "scripts" / "smart-test", main / "scripts" / "real-smart-test")
        _executable(main / "scripts" / "smart-test", MAIN_STUB)
        self.gate = Path(_git(main, "rev-parse", "--path-format=absolute", "--git-common-dir")
                         .strip()) / "hypergumbo-test-gate" / "gate"

    @property
    def wt(self) -> Path:
        return self.worktrees[0]

    def file(self, name: str) -> Path:
        return self.tmp / name

    def env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in _environment(self.tmp).items()
               if not k.startswith(("PREPR_", "HG_TEST_GATE_", "SELF_", "GATE_TEST_"))
               and k not in ("FAIL_ON", "REFUSE_ON", "PASS_LINE")}
        env.update(CALLS=str(self.calls), GATE_TEST_SUMMARY=str(self.logs / "prepr.txt"),
                   GATE_TEST_MARK=str(self.file("mark")), GATE_TEST_HELD=str(self.file("held")),
                   GATE_TEST_LET_GO=str(self.file("let-go")), HG_TEST_GATE_GIVE_UP="150")
        env.update(extra)
        return env

    def _start(self, argv: list[str], cwd: Path, log: str, env: dict[str, str]) -> subprocess.Popen[bytes]:
        with open(self.file(log), "w") as out:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        self.started.append(proc)
        return proc

    def prepr(self, **extra: str) -> subprocess.Popen[bytes]:
        return self._start(["bash", str(self.main / "scripts" / "prepr"), str(self.logs), "w"],
                           self.tmp, "prepr.out", self.env(**extra))

    def smart_test(self, where: Path, *args: str, log: str = "run.log",
                   **extra: str) -> subprocess.Popen[bytes]:
        return self._start(["bash", str(where / "scripts" / "smart-test"), "--no-select-shadow",
                            "--no-select-union", "-n0", "-p", "no:cacheprovider", *args],
                           where, log, self.env(**extra))

    def read(self, name: str) -> str:
        path = self.file(name)
        return path.read_text() if path.exists() else ""

    def summary(self) -> list[str]:
        path = self.logs / "prepr.txt"
        return path.read_text().splitlines() if path.exists() else []

    def steps(self) -> list[str]:
        return self.calls.read_text().splitlines()

    def gate_free(self) -> bool:
        fd = os.open(self.gate, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)

    def end(self) -> None:
        """Kill what this bed started, by the pids it recorded."""
        for proc in self.started:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            proc.wait(timeout=30)
        for pid in self.sleepers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture
def bed(tmp_path: Path):
    made: list[Bed] = []

    def make(worktrees: int = 1) -> Bed:
        made.append(Bed(tmp_path, worktrees))
        return made[-1]

    yield make
    for b in made:
        b.end()


def _waiting_line(text: str) -> str:
    return next((line for line in text.splitlines() if ": WAITING: " in line), "")


# ---------------------------------------------------------------------------------------
# (1) With a pre-PR run going in one checkout, a run in a linked worktree does not start its
# tests until that run has ended, and says why while it waits.

def test_a_run_in_a_linked_worktree_waits_for_the_pre_pr_run_and_says_why(bed) -> None:
    b = bed()
    prepr = b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")
    run = b.smart_test(b.wt, "tests/test_mark.py")
    assert _until(lambda: _waiting_line(b.read("run.log")) or b.file("mark").exists())
    assert not b.file("mark").exists(), "the worktree's test ran beside the pre-PR run"
    line = _waiting_line(b.read("run.log"))
    assert line.startswith("smart-test: WAITING: the pre-PR run of ") and str(b.main) in line, line
    assert f"pid {prepr.pid}" in line and 'at "self-selected run"' in line, line
    for told in ("gives up at", "(exit 75)", "in the background", "keep writing code",
                 "do not kill either run", "do not run pytest directly"):
        assert told in line, told
    # A second run in that worktree is told the first is queued, and is offered no kill.
    second = subprocess.run(["bash", str(b.wt / "scripts" / "smart-test"), "tests/test_mark.py"],
                            cwd=b.wt, env=b.env(), capture_output=True, text=True, timeout=60)
    assert second.returncode == 1
    assert f"is queued behind the pre-PR run of {b.main}" in second.stderr, second.stderr
    assert "kill " not in second.stderr.replace("do not kill it", ""), second.stderr
    b.file("release").touch()
    assert prepr.wait(timeout=120) == 0, b.summary()
    assert run.wait(timeout=120) == 0, b.read("run.log")
    assert b.read("mark").startswith("DONE"), (
        f"the worktree's test saw the pre-PR run's summary end in {b.read('mark')!r}")
    assert "smart-test: the pre-PR run ended at " in b.read("run.log")
    assert not (b.wt / ".ci" / ".smart-test.lock.pid").exists()


def test_a_waiting_run_gives_up_at_its_bound_with_exit_75_and_runs_nothing(bed) -> None:
    b = bed()
    b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")
    run = b.smart_test(b.wt, "tests/test_mark.py", HG_TEST_GATE_GIVE_UP="2")
    assert run.wait(timeout=120) == 75, b.read("run.log")
    assert "smart-test: GAVE UP after 2 s: the pre-PR run of " in b.read("run.log")
    assert not b.file("mark").exists()
    b.file("release").touch()


def test_a_waiting_run_says_when_the_step_it_waits_behind_changes(bed) -> None:
    """A stand-in pre-PR run takes the gate with the helper's own functions and moves from
    one step to the next on a signal file; the waiting run notes the change once."""
    b = bed()
    holder = b.file("holder.sh")
    holder.write_text(f"""source scripts/lib/test-gate.sh
test_gate_take "$PWD" || exit 1
test_gate_step "first step"; touch {b.file('took')}
until [ -e {b.file('next')} ]; do sleep 0.1; done
test_gate_step "second step"
until [ -e {b.file('release')} ]; do sleep 0.1; done
""")
    b._start(["bash", str(holder)], b.main, "holder.out", b.env())
    assert _until(b.file("took").exists), b.read("holder.out")
    run = b.smart_test(b.wt, "tests/test_mark.py", HG_TEST_GATE_NOTE_EVERY="1")
    assert _until(lambda: _waiting_line(b.read("run.log")))
    assert 'at "first step"' in _waiting_line(b.read("run.log"))
    b.file("next").touch()
    assert _until(lambda: 'still waiting: the pre-PR run is at "second step" since ' in b.read("run.log"))
    assert not b.file("mark").exists()
    b.file("release").touch()
    assert run.wait(timeout=120) == 0, b.read("run.log")
    assert b.read("run.log").count("still waiting") == 1, b.read("run.log")


def _lock_holders(lock: Path) -> list[str]:
    """The pids with a descriptor on ``lock`` (the link under /proc/<pid>/fd)."""
    found = subprocess.run(["find", "/proc", "-maxdepth", "3", "-path", "/proc/[0-9]*/fd/*",
                            "-lname", str(lock)], capture_output=True, text=True).stdout
    return sorted({line.split("/")[2] for line in found.split()})


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL], ids=["SIGTERM", "SIGKILL"])
def test_a_killed_waiting_run_leaves_its_checkout_free_for_the_next_run(bed, how: int) -> None:
    """The first thing a worker meets after its foreground call is cut: the next run in that
    worktree queues at once, and is not refused naming processes to kill."""
    b = bed()
    _held_by_a_pre_pr_run(b)
    first = b.smart_test(b.wt, "tests/test_mark.py")
    assert _until(lambda: _waiting_line(b.read("run.log")))
    os.kill(first.pid, how)  # the run's own shell, as a cut would
    first.wait(timeout=30)
    lock = (b.wt / ".ci" / ".smart-test.lock").resolve()
    assert _until(lambda: not _lock_holders(lock), 5), (
        f"after the run's shell died, {_lock_holders(lock)} still hold its checkout lock")
    second = b.smart_test(b.wt, "tests/test_mark.py", log="second.log")
    assert _until(lambda: _waiting_line(b.read("second.log")) or second.poll() is not None)
    assert "Another smart-test" not in b.read("second.log"), b.read("second.log")
    assert _waiting_line(b.read("second.log")), b.read("second.log")
    b.file("release").touch()
    assert second.wait(timeout=120) == 0, b.read("second.log")


def _helper_waits(shell: int) -> list[float]:
    """The ``-w`` of every ``flock`` that is a child of the process ``shell``."""
    found = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            if int(stat.read_text().rsplit(")", 1)[1].split()[1]) != shell:
                continue
            argv = (stat.parent / "cmdline").read_text().split("\0")
        except (OSError, ValueError, IndexError):
            continue
        if "flock" in argv and "-w" in argv:
            found.append(float(argv[argv.index("-w") + 1]))
    return found


def test_a_waiting_run_never_sleeps_longer_than_a_stop_may_take(bed) -> None:
    """bash can miss a stop signal that lands between its last look and its wait for the
    helper (35 of 1,500 in a loop that sends one in the first milliseconds), and then ends
    only when the helper does. So the helper's own bound is the longest a stopped run can
    linger, and it must lie well under the 30 s the test above gives it."""
    b = bed()
    _held_by_a_pre_pr_run(b)
    run = b.smart_test(b.wt, "tests/test_mark.py")
    waits: list[float] = []
    assert _until(lambda: waits.extend(_helper_waits(run.pid)) or waits), b.read("run.log")
    assert max(waits) <= 10, waits
    b.file("release").touch()
    assert run.wait(timeout=120) == 0, b.read("run.log")


@pytest.mark.parametrize("value", ["0", "-5", "1.5", "never", " 60"])
def test_a_bound_takes_a_positive_whole_number_of_seconds_and_nothing_else(bed, value: str) -> None:
    b = bed()
    done = subprocess.run(["bash", str(b.wt / "scripts" / "smart-test"), "tests/test_mark.py"],
                          cwd=b.wt, env=b.env(HG_TEST_GATE_GIVE_UP=value), capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 2 and "a positive whole number of seconds" in done.stderr, done.stderr
    assert not b.file("mark").exists()


@pytest.mark.parametrize("script", ["typed-self-map", "check-package-coverage"])
def test_the_two_long_scripts_wait_too(bed, script: str) -> None:
    b = bed()
    b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")
    done = subprocess.run(["bash", str(b.wt / "scripts" / script)], cwd=b.wt,
                          env=b.env(HG_TEST_GATE_GIVE_UP="2"), capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 75, done.stdout + done.stderr
    assert f"{script}: WAITING: the pre-PR run of {b.main}" in done.stderr, done.stderr
    b.file("release").touch()


# ---------------------------------------------------------------------------------------
# (2) A pre-PR run started while a worktree's test run is live waits for it, then starts,
# without the ten-minute window; a run queued behind it does not extend the wait.

def test_a_pre_pr_run_waits_for_a_live_run_and_not_for_one_queued_behind_it(bed) -> None:
    b = bed(worktrees=2)
    b.logs.mkdir()
    (b.logs / "prepr.txt").write_text("branch x head y started 01:00:00Z\nDONE 01:30:00Z\n")
    hold = b.smart_test(b.wt, "tests/test_hold.py", log="hold.log")
    assert _until(b.file("held").exists), b.read("hold.log")
    prepr = b.prepr(PREPR_START_WAIT="90")
    assert _until(lambda: "prepr: waiting up to" in b.read("prepr.out")), b.read("prepr.out")
    first = next(line for line in b.read("prepr.out").splitlines() if "waiting up to" in line)
    assert first.startswith("prepr: waiting up to 1 min for test runs of this repository to end "
                            "(none starts meanwhile): "), first
    assert str(b.wt) in first and "smart-test since" in first, first
    # The summary line follows the stderr line (prepr writes them in that
    # order): wait for it rather than read the instant the first appears.
    assert _until(lambda: b.summary()[-1].startswith("WAITING to start since ")), (
        "while it waits, the summary's last line is an earlier run's verdict", b.summary())
    assert str(b.wt) in b.summary()[-1], b.summary()
    assert not b.steps(), "a step ran beside the live run"
    queued = b.smart_test(b.worktrees[1], "tests/test_mark.py", log="queued.log")
    assert _until(lambda: _waiting_line(b.read("queued.log")))
    b.file("let-go").touch()
    assert hold.wait(timeout=120) == 0, b.read("hold.log")
    assert prepr.wait(timeout=120) == 0, b.summary()
    summary = b.summary()
    assert summary[0].startswith("branch ") and " after waiting " in summary[0], summary
    assert str(b.wt) in summary[0] and summary[-1].startswith("DONE"), summary
    assert queued.wait(timeout=120) == 0, b.read("queued.log")
    assert b.read("mark").startswith("DONE"), "the queued run ran after the pre-PR run"


def test_at_its_bound_the_start_is_refused_naming_the_run_and_nothing_ran(bed) -> None:
    """The refusal adds its line: an earlier run's summary in that log directory stays."""
    b = bed()
    b.logs.mkdir()
    (b.logs / "prepr.txt").write_text("branch x head y started 01:00:00Z\nDONE 01:30:00Z\n")
    hold = b.smart_test(b.wt, "tests/test_hold.py", log="hold.log")
    assert _until(b.file("held").exists), b.read("hold.log")
    prepr = b.prepr(PREPR_START_WAIT="2")
    assert prepr.wait(timeout=120) == 2
    summary = b.summary()
    assert summary[:2] == ["branch x head y started 01:00:00Z", "DONE 01:30:00Z"], summary
    assert len(summary) == 4 and summary[2].startswith("WAITING to start since "), summary
    assert "prepr: waiting up to 2 s" in b.read("prepr.out"), b.read("prepr.out")
    assert summary[-1].startswith("REFUSED: after 2 s these runs are still going: "), summary
    assert str(b.wt) in summary[-1] and "the runs queued behind this one now start" in summary[-1]
    assert not b.steps()
    b.file("let-go").touch()
    assert hold.wait(timeout=120) == 0


def test_a_second_pre_pr_run_of_the_repository_is_refused_at_once_naming_the_first(bed) -> None:
    b = bed()
    first = b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")
    other_logs = b.tmp / "logs2"
    done = subprocess.run(["bash", str(b.wt / "scripts" / "prepr"), str(other_logs), "w"],
                          cwd=b.tmp, env=b.env(), capture_output=True, text=True, timeout=60)
    assert done.returncode == 2, done.stderr
    said = (other_logs / "prepr.txt").read_text().splitlines()[-1]
    assert said.startswith(f"REFUSED: another pre-PR run of this repository is going: {b.main} "
                           f"(pid {first.pid}, since "), said
    assert 'at "self-selected run"' in said and said.endswith("start this one after it ends"), said
    b.file("release").touch()
    assert first.wait(timeout=120) == 0


# ---------------------------------------------------------------------------------------
# (3) The pre-PR run's own steps, auto-pr's manifest run and anything in another repository
# are not delayed.

# On overlayfs (CI's containers) and btrfs the device and inode /proc/locks prints are not the
# numbers stat gives. A `stat` that reports another device stands in for such a file system:
# the holder must be found without comparing the two.
STAT_ON_ANOTHER_DEVICE = """#!/bin/bash
case " $* " in *" %d "*) d=$({stat} "$@") && echo $((d + 1)); exit ;; esac
exec {stat} "$@"
"""


def _stat_on_another_device(b: "Bed") -> dict[str, str]:
    shim = b.tmp / "another-device"
    _executable(shim / "stat", STAT_ON_ANOTHER_DEVICE.format(stat=shutil.which("stat")))
    return {"PATH": f"{shim}:{os.environ['PATH']}"}


@pytest.mark.parametrize("spelling", ["physical", "through a symlink", "stat on another device"])
def test_the_pre_pr_runs_own_real_smart_test_step_does_not_wait(bed, spelling: str) -> None:
    b = bed()
    root = b.main
    extra: dict[str, str] = {}
    if spelling == "through a symlink":
        root = b.tmp / "main-link"
        root.symlink_to(b.main)
    elif spelling == "stat on another device":
        extra = _stat_on_another_device(b)
    prepr = b.prepr(SELF_REAL=str(root / "scripts" / "real-smart-test"),
                    SELF_REAL_LOG=str(b.file("own.log")), HG_TEST_GATE_GIVE_UP="20", **extra)
    assert prepr.wait(timeout=180) == 0, (b.summary(), b.read("own.log"))
    assert "WAITING" not in b.read("own.log"), b.read("own.log")
    assert b.read("mark").startswith("self-selected run starting"), (
        "the step's test ran while the pre-PR run was at its self-selected step")


def test_the_manifest_run_in_a_worktree_does_not_wait(bed) -> None:
    """auto-pr's only test-machinery call is `smart-test --manifest`: no tests run."""
    b = bed()
    b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")
    done = subprocess.run(["bash", str(b.wt / "scripts" / "smart-test"), "--manifest"], cwd=b.wt,
                          env=b.env(HG_TEST_GATE_GIVE_UP="2"), capture_output=True, text=True,
                          timeout=120)
    assert "WAITING" not in done.stderr and done.returncode != 75, done.stderr
    assert "# Generated by smart-test at " in (b.wt / ".ci" / "affected-tests.txt").read_text()
    assert not b.gate_free(), "the pre-PR run is still going"  # reach
    b.file("release").touch()


def _held_by_a_pre_pr_run(b: Bed) -> None:
    b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")))
    assert _until(b.file("self-started").exists), b.read("prepr.out")


# Each door the gate once had: with the gate held by a pre-PR run in the main checkout, a run
# in the worktree waits whatever the variable says, and `--manifest` with a test file (which
# runs it) waits like any run.
DOORS = {
    "CI=false": ({"CI": "false"}, []),
    "CI=1": ({"CI": "1"}, []),
    "SMART_TEST_ACTIVE=1": ({"SMART_TEST_ACTIVE": "1"}, []),
    "GIT_DIR elsewhere": ({"GIT_DIR": "ELSEWHERE/.git"}, []),
    "GIT_COMMON_DIR elsewhere": ({"GIT_COMMON_DIR": "ELSEWHERE/.git"}, []),
    "GIT_CONFIG_COUNT=1 with no key": ({"GIT_CONFIG_COUNT": "1"}, []),
    "GIT_CONFIG_PARAMETERS garbage": ({"GIT_CONFIG_PARAMETERS": "'x"}, []),
    "--manifest with a test file": ({}, ["--manifest"]),
    "target mode on the worktree": ({"SMART_TEST_TARGET_ROOT": "WT"}, []),
}


@pytest.mark.parametrize("door", list(DOORS))
def test_no_variable_or_flag_opens_the_gate(bed, door: str) -> None:
    b = bed()
    elsewhere = b.tmp / "elsewhere"
    _git(b.tmp, "init", "-q", str(elsewhere))
    extra, flags = DOORS[door]
    extra = {k: v.replace("ELSEWHERE", str(elsewhere)).replace("WT", str(b.wt))
             for k, v in extra.items()}
    # Target mode is the main checkout's real script pointed at the worktree.
    script = (b.main / "scripts" / "real-smart-test" if "SMART_TEST_TARGET_ROOT" in extra
              else b.wt / "scripts" / "smart-test")
    _held_by_a_pre_pr_run(b)
    done = subprocess.run(["bash", str(script), *flags, "tests/test_mark.py", "-n0", "-p",
                           "no:cacheprovider"], cwd=b.wt,
                          env=b.env(HG_TEST_GATE_GIVE_UP="2", **extra), capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 75, done.stdout + done.stderr
    assert "smart-test: WAITING: the pre-PR run of " in done.stderr, done.stderr
    assert not b.file("mark").exists(), "the test ran beside the pre-PR run"
    b.file("release").touch()


# A stand-in pre-PR run in the main checkout: the gate taken with the helper's own functions,
# its state written, then whatever a case adds, then a wait for the release file.
HOLDER = """source scripts/lib/test-gate.sh
test_gate_take "$PWD" || exit 1
test_gate_step "a step"
{more}
touch {took}
until [ -e {release} ]; do sleep 0.1; done
"""


def _stand_in(b: Bed, more: str = "") -> None:
    holder = b.file("holder.sh")
    holder.write_text(HOLDER.format(more=more, took=b.file("took"), release=b.file("release")))
    b._start(["bash", str(holder)], b.main, "holder.out", b.env())
    assert _until(b.file("took").exists), b.read("holder.out")


def test_a_child_of_the_pre_pr_run_in_another_checkout_does_not_open_the_gate(bed) -> None:
    """Every child of prepr not started through `step` shares the gate's lock; one that has
    changed directory to a worktree (the start barrier's subshells did, for a moment) is not
    the pre-PR run, and a run in that worktree still waits."""
    b = bed()
    _stand_in(b, more=f'( cd "{b.wt}" && touch {b.file("in-wt")} && sleep 120 ) &')
    assert _until(b.file("in-wt").exists)
    done = subprocess.run(["bash", str(b.wt / "scripts" / "smart-test"), "tests/test_mark.py",
                           "-n0", "-p", "no:cacheprovider"], cwd=b.wt,
                          env=b.env(HG_TEST_GATE_GIVE_UP="2"), capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 75 and "WAITING" in done.stderr, done.stdout + done.stderr
    assert not b.file("mark").exists()
    b.file("release").touch()


# A run started (by a test) inside a run that holds `runs`: the outer holds the lock in a
# process that then starts the inner through Python's subprocess, which closes descriptors.
NESTED = """exec 7>>"$RUNS_FILE"; flock -s 7
exec python3 -c 'import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)' "$@"
"""


@pytest.mark.parametrize("whose", ["this repository's", "another repository's"])
def test_a_run_inside_a_run_that_holds_runs_does_not_wait(bed, whose: str) -> None:
    b = bed()
    _stand_in(b)
    runs = b.gate.parent / "runs"
    if whose != "this repository's":
        other = b.tmp / "other-repo"
        _git(b.tmp, "init", "-q", str(other))
        runs = other / ".git" / "hypergumbo-test-gate" / "runs"
        runs.parent.mkdir(parents=True)
    runs.touch()
    done = subprocess.run(["bash", "-c", NESTED, "outer", "bash", str(b.wt / "scripts" / "smart-test"),
                           "tests/test_mark.py", "-n0", "-p", "no:cacheprovider"], cwd=b.wt,
                          env=b.env(HG_TEST_GATE_GIVE_UP="2", RUNS_FILE=str(runs)),
                          capture_output=True, text=True, timeout=120)
    if whose == "this repository's":
        assert done.returncode == 0 and "WAITING" not in done.stderr, done.stdout + done.stderr
        assert b.file("mark").exists()
    else:
        assert done.returncode == 75 and "WAITING" in done.stderr, done.stdout + done.stderr
        assert not b.file("mark").exists()
    b.file("release").touch()


def test_a_checkout_in_no_repository_does_not_wait_and_says_so(tmp_path: Path) -> None:
    done = subprocess.run(["bash", "-c", f'source "{SCRIPTS}/lib/test-gate.sh"; '
                           'test_gate_pass a-run "$1"', "x", str(tmp_path)],
                          capture_output=True, text=True, timeout=60,
                          env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)})
    assert done.returncode == 0, done.stderr
    assert done.stderr == f"a-run: {tmp_path} is in no git repository: this run waits for no pre-PR run\n"


def test_a_git_that_fails_otherwise_stops_the_run_with_its_message(tmp_path: Path) -> None:
    """A broken environment is neither waited for nor run through: one line, git's words."""
    repo = _scratch_repo(tmp_path / "repo")
    (repo / ".git" / "config").write_text("[core\ngarbage\n")
    done = subprocess.run(["bash", "-c", f'source "{SCRIPTS}/lib/test-gate.sh"; '
                           'test_gate_pass a-run "$1"', "x", str(repo)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 2, done.stderr
    lines = done.stderr.splitlines()
    assert len(lines) == 1 and lines[0].startswith(f"a-run: git fails in {repo}, so the test gate "
                                                   "cannot be found: fatal: bad config line 1"), lines


def test_every_run_prepr_starts_goes_through_step() -> None:
    """`step` closes the gate's descriptor and starts the command under WITH_PARENT: a test run
    started otherwise would hold the gate after prepr had ended. `step_beside <log>` does both
    for a command that goes on beside the next steps."""
    started = []
    text = (SCRIPTS / "prepr").read_text()
    for helper in (r"^step\(\) \{(.*)\}$", r"^step_beside\(\) \{\n(.*?)^\}$"):
        (body,) = re.findall(helper, text, re.MULTILINE | (re.DOTALL if "beside" in helper else 0))
        assert "WITH_PARENT" in body and "{TEST_GATE_FD}>&-" in body, body
    for n, line in enumerate(text.splitlines(), 1):
        code = line.split(" #", 1)[0]
        if code.lstrip().startswith("#"):
            continue
        for script in ("smart-test", "typed-self-map", "typed-self-map-remote",
                       "check-package-coverage"):
            for at in re.finditer(rf"scripts/{script}(?![\w-])", code):
                before = code[:at.start()].rstrip()
                if before.endswith("[ -x"):
                    continue
                started.append(script)
                assert re.search(r'(^|\s)step$|(^|\s)step_beside "[^"]+"$', before), (
                    f"scripts/prepr:{n} starts {script} without step")
    assert "typed-self-map-remote" in started, started
    assert len(started) >= 6, started  # reach


def test_a_gate_held_in_one_repository_holds_nothing_in_another(bed, tmp_path: Path) -> None:
    """The real repository's gate is not this test's to touch: a scratch gate is held, and
    a run in a second scratch repository starts at once."""
    holder = bed()
    holder.gate.parent.mkdir(parents=True, exist_ok=True)
    holder.gate.touch()
    fd = os.open(holder.gate, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        other = Bed(tmp_path / "other", worktrees=1)
        try:
            done = subprocess.run(["bash", str(other.wt / "scripts" / "smart-test"),
                                   "tests/test_mark.py", "-n0", "-p", "no:cacheprovider"],
                                  cwd=other.wt, env=other.env(HG_TEST_GATE_GIVE_UP="2"),
                                  capture_output=True, text=True, timeout=120)
        finally:
            other.end()
        assert done.returncode == 0 and "WAITING" not in done.stderr, done.stdout + done.stderr
    finally:
        os.close(fd)


def test_neither_the_tracker_nor_auto_pr_knows_the_gate() -> None:
    """The tracker's sync runs no tests and auto-pr's one test-machinery call is the exempt
    --manifest: neither may wait on, or deadlock with, a pre-PR run of its own checkout."""
    users = _git(REPO, "grep", "-l", "-E", r"test-gate\.sh|hypergumbo-test-gate|prepr_gate",
                 "--", ".").split()
    assert "scripts/smart-test" in users and "scripts/prepr" in users, users  # reach
    assert not [u for u in users if u.startswith("packages/hypergumbo-tracker/")], users
    assert "scripts/auto-pr" not in users and "scripts/lib/forgejo-api.sh" not in users, users


# ---------------------------------------------------------------------------------------
# (4) A pre-PR run killed with SIGKILL leaves the gate free; its running step ends.

def _path_without_setpriv(where: Path, path: str) -> str:
    """A PATH with every program of this one but setpriv (each name's first, as PATH finds it)."""
    where.mkdir(parents=True, exist_ok=True)
    for directory in path.split(os.pathsep):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if name != "setpriv" and not (where / name).exists() and not (where / name).is_symlink():
                (where / name).symlink_to(Path(directory) / name)
    assert shutil.which("setpriv", path=str(where)) is None  # reach
    return str(where)


def _under_with_parent(tmp_path: Path, script: str) -> subprocess.CompletedProcess[str]:
    """``script`` run by a shell that took WITH_PARENT from the helper, with no setpriv on PATH."""
    path = _path_without_setpriv(tmp_path / "bin", os.environ["PATH"])
    return subprocess.run(["bash", "-c", f'source "{SCRIPTS}/lib/test-gate.sh"\n{script}\n:'],
                          env={**os.environ, "PATH": path}, capture_output=True, text=True,
                          timeout=60)


def test_without_setpriv_a_command_dies_of_sigpipe_as_under_setpriv(tmp_path: Path) -> None:
    done = _under_with_parent(tmp_path, '[ "${WITH_PARENT[0]}" = python3 ] || exit 9\n'
                              '"${WITH_PARENT[@]}" bash -c \'yes | head -1 > /dev/null; '
                              'echo "${PIPESTATUS[0]}"; :\'')
    assert done.returncode == 0 and done.stdout == "141\n", (done.stdout, done.stderr)


def test_without_setpriv_a_command_whose_shell_died_before_it_started_ends(tmp_path: Path) -> None:
    """The shell starts the command and exits at once, before Python has set the signal."""
    pid_file = tmp_path / "pid"
    done = _under_with_parent(tmp_path, f'"${{WITH_PARENT[@]}}" sleep 60 &\necho $! > {pid_file}')
    assert done.returncode == 0, done.stderr
    pid = int(pid_file.read_text())
    try:
        assert _until(lambda: _gone_or_zombie(pid), 10), \
            "the command outlived the shell that started it"
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize("setpriv", ["setpriv", "no setpriv"])
def test_a_sigkilled_pre_pr_run_leaves_the_gate_free_and_its_step_ends(bed, setpriv: str) -> None:
    """Without setpriv the parent-death signal is set by the helper's Python wrapper: the
    same behaviour on every machine."""
    b = bed()
    extra = ({} if setpriv == "setpriv"
             else {"PATH": _path_without_setpriv(b.tmp / "bin", b.env()["PATH"])})
    prepr = b.prepr(SELF_STARTED=str(b.file("self-started")), SELF_RELEASE=str(b.file("release")),
                    SELF_SLEEPER=str(b.file("sleeper")), **extra)
    assert _until(lambda: b.file("self-started").exists() and b.read("sleeper").strip())
    b.sleepers.append(int(b.read("sleeper")))
    step = int(b.read("self-started"))
    assert not b.gate_free(), "the gate is held while the run goes"  # reach
    os.kill(prepr.pid, signal.SIGKILL)
    prepr.wait(timeout=30)
    assert _until(b.gate_free, 30), (
        "the gate outlived the pre-PR run: a child (the sleeper its step left) holds it")
    assert _until(lambda: _gone_or_zombie(step), 60), \
        "the running step outlived the pre-PR run"
    run = subprocess.run(["bash", str(b.wt / "scripts" / "smart-test"), "tests/test_mark.py",
                          "-n0", "-p", "no:cacheprovider"], cwd=b.wt,
                         env=b.env(HG_TEST_GATE_GIVE_UP="5"), capture_output=True, text=True,
                         timeout=120)
    assert run.returncode == 0 and "WAITING" not in run.stderr, run.stderr


# ---------------------------------------------------------------------------------------
# Behaviours each guarded by one test: the turnstile's order, the rate of "still waiting",
# the two default bounds, the rebuild stopped at the start, an unreadable holder, the
# package-coverage pytest ending with its script, and the take retried past a turnstile.

def _scratch_repo(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    _git(where, "init", "-q")
    return where


# The helper's own turnstile, run alone in a scratch repository; `flock` is logged first.
TURNSTILE = """source "$1"; log=$2
flock() { echo "flock $*" >> "$log"; command flock "$@"; }
test_gate_pass a-run "$3"; rc=$?
echo "runs $TEST_GATE_RUNS_FD" >> "$log"
exit $rc
"""


def _turnstile(repo: Path, log: Path, **env: str) -> subprocess.Popen[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("HG_TEST_GATE_")}
    return subprocess.Popen(["bash", "-c", TURNSTILE, "x", str(SCRIPTS / "lib" / "test-gate.sh"),
                             str(log), str(repo)], env={**clean, **env}, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)


def _gate_of(repo: Path) -> Path:
    gate = repo / ".git" / "hypergumbo-test-gate" / "gate"
    gate.parent.mkdir(parents=True, exist_ok=True)
    gate.touch()
    return gate


def _state(repo: Path, step: str) -> None:
    state = repo / ".git" / "hypergumbo-test-gate" / "state"
    (state.parent / "state.new").write_text(f"pid={os.getpid()}\ncheckout=/elsewhere\nsince=1\n"
                                            f"step={step}\nstep_since=1\n")
    (state.parent / "state.new").rename(state)


def test_the_turnstile_lets_go_of_the_gate_only_after_it_holds_runs(tmp_path: Path) -> None:
    """Released first, the gate would let a pre-PR run in between: its barrier would find no
    run going, and this run would start beside it."""
    log = tmp_path / "flock.log"
    proc = _turnstile(_scratch_repo(tmp_path / "repo"), log)
    assert proc.wait(timeout=60) == 0, proc.stderr.read()
    lines = log.read_text().splitlines()
    runs = lines[-1].split()[1]
    took = lines.index(f"flock -s {runs}")
    let_go = next(n for n, line in enumerate(lines) if line.startswith("flock -u "))
    assert took < let_go, lines


def test_still_waiting_is_said_at_most_once_per_note_period(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path / "repo")
    fd = os.open(_gate_of(repo), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        _state(repo, "step 0")
        proc = _turnstile(repo, tmp_path / "flock.log", HG_TEST_GATE_NOTE_EVERY="8",
                          HG_TEST_GATE_GIVE_UP="11")
        n = 0
        while proc.poll() is None:  # the step changes three times a second
            n += 1
            _state(repo, f"step {n}")
            time.sleep(0.3)
        err = proc.stderr.read()
    finally:
        os.close(fd)
    assert proc.returncode == 75, err
    assert 1 <= err.count("still waiting") <= 2, err


def test_the_default_bounds_are_the_ones_the_help_states(bed, tmp_path: Path) -> None:
    """A waiting run gives up 3 hours after it began; a pre-PR run's start waits up to 20
    minutes for the runs already going."""
    helps = " ".join(subprocess.run(["bash", str(SCRIPTS / "prepr"), "--help"], capture_output=True,
                                    text=True).stdout.split())
    assert "it gives up after 3 hours with exit 75" in helps
    assert "up to 20 minutes (PREPR_START_WAIT)" in helps and "(default 1200;" in helps
    repo = _scratch_repo(tmp_path / "repo")
    fd = os.open(_gate_of(repo), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        began = time.time()
        proc = _turnstile(repo, tmp_path / "flock.log")
        ready, _, _ = select.select([proc.stderr], [], [], 60)
        line = proc.stderr.readline() if ready else "no line within 60 s"
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        os.close(fd)
    at = line.split("gives up at ", 1)[1][:6]
    assert at in {time.strftime("%H:%MZ", time.gmtime(began + 10800 + d)) for d in (0, 60)}, line
    b = bed()
    b.smart_test(b.wt, "tests/test_hold.py", log="hold.log")
    assert _until(b.file("held").exists), b.read("hold.log")
    prepr = b.prepr()
    assert _until(lambda: "prepr: waiting up to " in b.read("prepr.out")), b.read("prepr.out")
    assert "prepr: waiting up to 20 min for test runs" in b.read("prepr.out"), b.read("prepr.out")
    b.file("let-go").touch()
    assert prepr.wait(timeout=120) == 0, b.summary()


def test_a_pre_pr_run_stops_a_graph_rebuild_that_is_running_at_its_start(bed) -> None:
    b = bed()
    work = b.tmp / "rebuild"
    work.mkdir()
    rebuild = subprocess.Popen(["bash", "-c", "sleep 300; :", "graph-rebuild"],
                               start_new_session=True)
    try:
        (work / "rebuild.pid").write_text(f"{rebuild.pid}\n")
        prepr = b.prepr(HG_GRAPH_REBUILD_DIR=str(work))
        assert prepr.wait(timeout=120) == 0, b.summary()
        assert rebuild.wait(timeout=30) == -signal.SIGTERM
    finally:
        if rebuild.poll() is None:
            rebuild.kill()
            rebuild.wait()


# A holder the kernel will not describe to another process: not dumpable, so its /proc/<pid>/fd
# and cwd cannot be read by a process without CAP_SYS_PTRACE.
UNREADABLE = """import ctypes, fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR)
fcntl.flock(fd, fcntl.LOCK_EX)
ctypes.CDLL(None).prctl(4, 0)  # PR_SET_DUMPABLE
open(sys.argv[2], "w").close()
time.sleep(120)
"""


def test_a_holder_that_cannot_be_read_is_waited_for(tmp_path: Path) -> None:
    repo = _scratch_repo(tmp_path / "repo")
    ready = tmp_path / "ready"
    holder = subprocess.Popen([sys.executable, "-c", UNREADABLE, str(_gate_of(repo)), str(ready)],
                              cwd="/")
    try:
        assert _until(ready.exists, 30)
        proc = _turnstile(repo, tmp_path / "flock.log", HG_TEST_GATE_GIVE_UP="2")
        assert proc.wait(timeout=60) == 75, proc.stderr.read()
        assert "a-run: WAITING: " in proc.stderr.read()
    finally:
        holder.kill()
        holder.wait()


def test_check_package_coverage_serial_ends_its_pytest_when_it_dies(bed) -> None:
    b = bed()
    stubs = b.tmp / "stub-bin"
    _executable(stubs / "pytest", f'#!/bin/bash\necho $$ > {b.file("pytest-pid")}\nsleep 300\n')
    run = b._start(["bash", str(b.wt / "scripts" / "check-package-coverage"), "--serial", "core"],
                   b.wt, "pkgcov.log", b.env(PATH=f"{stubs}:{b.env()['PATH']}",
                                             PKGCOV_DIR=str(b.tmp / "pkgcov")))
    assert _until(lambda: b.read("pytest-pid").strip(), 60), b.read("pkgcov.log")
    pytest_pid = int(b.read("pytest-pid"))
    b.sleepers.append(pytest_pid)
    os.kill(run.pid, signal.SIGKILL)  # the script, not its group
    run.wait(timeout=30)
    assert _until(lambda: _gone_or_zombie(pytest_pid), 20), \
        "the package's pytest outlived check-package-coverage --serial"


def _flock_children(pid: int) -> set[int]:
    """The `flock` processes whose parent is ``pid``."""
    found = set()
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                stat = Path(f"/proc/{entry}/stat").read_text()
            except OSError:
                continue
            name, rest = stat[stat.index("(") + 1:stat.rindex(")")], stat[stat.rindex(")") + 2:]
            if name == "flock" and rest.split()[1] == str(pid):
                found.add(int(entry))
    return found


def test_the_gate_take_waits_out_a_run_in_its_turnstile(bed) -> None:
    """A run holds the gate shared for the moment of its turnstile: prepr retries the take."""
    b = bed()
    b.gate.parent.mkdir(parents=True, exist_ok=True)
    b.gate.touch()
    fd = os.open(b.gate, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_SH)
    try:
        prepr = b.prepr()
        # Held until prepr's take has failed once: a second `flock` child of prepr, or prepr gone.
        takes: set[int] = set()
        assert _until(lambda: takes.update(_flock_children(prepr.pid)) or len(takes) >= 2
                      or prepr.poll() is not None, 60), takes
    finally:
        os.close(fd)
    assert prepr.wait(timeout=120) == 0, b.summary()
    assert b.summary()[-1].startswith("DONE"), b.summary()


# ---------------------------------------------------------------------------------------
# (5) What waits and what does not, where the workers and the orchestrator read it.

def test_the_pid_file_says_queued_before_the_waiting_line_is_printed(tmp_path: Path) -> None:
    """A second run started on seeing the WAITING line must find the first one queued. The
    line is held back by a full stderr pipe: what the pid file says meanwhile is what a run
    started at that moment would read."""
    repo = _scratch_repo(tmp_path / "repo")
    pidfile = tmp_path / "run.pid"
    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    try:
        while True:
            os.write(write_end, b"x" * 4096)
    except BlockingIOError:
        pass
    os.set_blocking(write_end, True)
    fd = os.open(_gate_of(repo), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    clean = {k: v for k, v in os.environ.items() if not k.startswith("HG_TEST_GATE_")}
    proc = subprocess.Popen(["bash", "-c", f'source "{SCRIPTS}/lib/test-gate.sh"; '
                             'test_gate_pass a-run "$1" "$2"', "x", str(repo), str(pidfile)],
                            env={**clean, "HG_TEST_GATE_GIVE_UP": "30"}, stderr=write_end,
                            start_new_session=True)
    os.close(write_end)
    try:
        assert _until(lambda: "waiting " in (pidfile.read_text() if pidfile.exists() else ""), 10), \
            "the WAITING line went out before the pid file said the run is queued"
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
        os.close(read_end)
        os.close(fd)


def test_runs_queued_behind_a_refused_pre_pr_run_say_it_gave_way(bed) -> None:
    b = bed(worktrees=2)
    hold = b.smart_test(b.wt, "tests/test_hold.py", log="hold.log")
    assert _until(b.file("held").exists), b.read("hold.log")
    prepr = b.prepr(PREPR_START_WAIT="6")
    assert _until(lambda: "prepr: waiting up to" in b.read("prepr.out")), b.read("prepr.out")
    queued = b.smart_test(b.worktrees[1], "tests/test_mark.py", log="queued.log")
    assert _until(lambda: _waiting_line(b.read("queued.log")))
    assert prepr.wait(timeout=120) == 2
    assert queued.wait(timeout=120) == 0, b.read("queued.log")
    assert "smart-test: the pre-PR run gave way at " in b.read("queued.log"), b.read("queued.log")
    assert "the pre-PR run ended" not in b.read("queued.log")
    b.file("let-go").touch()
    assert hold.wait(timeout=120) == 0


def test_check_package_coverage_says_what_its_with_parent_covers() -> None:
    header = " ".join(line.lstrip("# ") for line in
                      (SCRIPTS / "check-package-coverage").read_text().splitlines())
    assert "in --serial mode only" in header and "In the default parallel mode" in header


def test_the_playbook_and_agents_md_say_what_waits() -> None:
    playbook = (REPO / ".agent" / "agent_playbooks_protocols_sops_skills"
                / "multi-package-worktree-playbook.md").read_text()
    flat = " ".join(playbook.split())
    assert ("A test run started while the orchestrator's pre-PR run is going waits for it: run tests "
            "in the background and keep writing code.") in flat
    for said in ("gives up after 3 hours with exit 75", "Do not kill it",
                 "pytest started directly", "No message to the workers"):
        assert said in flat, said
    assert "ten minutes" not in flat and "once the workers are quiet" not in flat
    agents = " ".join((REPO / "AGENTS.md").read_text().split())
    assert "waits up to 20 minutes for the runs already going" in agents
    assert "while another worktree of the repository is running tests" not in agents
