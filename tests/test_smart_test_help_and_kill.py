# SPDX-License-Identifier: AGPL-3.0-or-later
"""smart-test answers a request for help itself, and a run ends with its shell.

HELP. ``--help`` and ``-h`` print smart-test's own switches and exit 0 before
the script does anything else: no lock, no stopped graph rebuild, no
selection, no file written. Without that case the argument loop hands every
``-*`` it does not name to pytest, so a request for help started a run's
selection and ended with pytest's usage text in the log. ``--pytest-help``
prints pytest's own. The help text is the ``Usage:`` block of the script's
header, so there is one list, and a test holds every switch the argument loop
names to appear in it.

A RUN ENDS WITH ITS SHELL. pytest is started so that the kernel sends it
SIGTERM when the smart-test shell dies (``setpriv --pdeathsig``): a SIGTERM
or a SIGKILL to the smart-test pid no longer leaves pytest running to its
end and holding the lock (pytest inherits the lock's descriptor on purpose:
two pytest runs must not share the machine and the run's files). A second
smart-test that is refused names the processes that hold the lock, as found
in /proc, and not a pid read from a file that a killed run leaves behind.

THE PID FILE IS REMOVED when a run ends: the selection used to replace the
script's EXIT trap with its own, so every self-selected run left
``.ci/.smart-test.lock.pid`` behind.

THE HARNESS is ``test_smart_test_zero_collect``'s: the shipped script copied
into a throwaway git repository, run for real.
"""

# covers: scripts/smart-test
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from test_smart_test_zero_collect import (
    SMART_TEST,
    _commit,
    _environment,
    _fixture_repo,
    _smart_test,
)

_TEXT = SMART_TEST.read_text()

QUICK = "def test_quick():\n    assert True\n"
# Says which process runs it, then outlasts any wait this file makes.
SLEEPER = (
    "import os, time\n"
    "from pathlib import Path\n\n"
    "def test_sleeps():\n"
    "    Path(os.environ['SLEEPER_PID_FILE']).write_text(f'{os.getpid()} {os.getppid()}')\n"
    "    time.sleep(300)\n"
)


def _repo(tmp_path: Path) -> Path:
    return _fixture_repo(tmp_path, {
        "tests/test_quick.py": QUICK,
        "tests/test_sleeper.py": SLEEPER,
    })


def _alive(pid: int) -> bool:
    """Whether ``pid`` is a running process (a zombie is not one)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _until(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return bool(condition())


class _Run:
    """A smart-test started in a session of its own, whose test sleeps."""

    def __init__(self, repo: Path, tmp_path: Path, *args: str) -> None:
        self.pid_file = tmp_path / "sleeper.pid"
        env = _environment(tmp_path)
        env["SLEEPER_PID_FILE"] = str(self.pid_file)
        self.log = (tmp_path / "run.log").open("w")
        self.shell = subprocess.Popen(
            ["bash", str(repo / "scripts" / "smart-test"),
             "--no-select-shadow", "--no-select-union", "-p", "no:cacheprovider", *args],
            cwd=repo, env=env, stdout=self.log, stderr=subprocess.STDOUT,
            start_new_session=True)
        assert _until(self.pid_file.exists, 120), (tmp_path / "run.log").read_text()
        time.sleep(0.2)
        self.test_pid, self.test_parent = map(int, self.pid_file.read_text().split())

    def processes(self) -> list[int]:
        return [pid for pid in (self.test_pid, self.test_parent) if _alive(pid)]

    def end(self) -> None:
        for pid in (self.shell.pid, self.test_pid, self.test_parent):
            for send in (os.killpg, os.kill):
                try:
                    send(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        self.shell.wait(timeout=30)
        self.log.close()


# --------------------------------------------------------------------------
# Help.

def _named_switches() -> set[str]:
    """Every switch the argument loop names in an arm of its own."""
    loop = _TEXT[_TEXT.index('for arg in "$@"; do\n    if [[ "$EXPECT_OPTION_VALUE"'):]
    loop = loop[:loop.index("\ndone\n")]
    return set(re.findall(r"^\s+(--[a-z][a-z-]*)\) ", loop, re.MULTILINE))


@pytest.mark.parametrize("spelling", ["--help", "-h"])
def test_help_prints_the_switches_and_starts_nothing(tmp_path, spelling: str) -> None:
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, spelling)
    assert done.returncode == 0, done.stderr
    assert "Usage:" in done.stdout and "--no-pass-cache" in done.stdout
    assert not (repo / ".ci").exists(), "the lock, a manifest or a log was written"
    assert not (tmp_path / "home" / "hg-calls.log").exists(), "a selection started"
    assert "Running" not in done.stdout + done.stderr
    assert "graph rebuild" not in done.stderr


def test_help_names_every_switch_of_the_argument_loop(tmp_path) -> None:
    named = _named_switches()
    assert {"--full", "--manifest", "--fresh-graph", "--no-prose-rule"} <= named, (
        "the loop was not read")
    shown = _smart_test(_repo(tmp_path), tmp_path, "--help").stdout
    missing = sorted(s for s in named | {"--help", "--pytest-help"}
                     if not re.search(rf"(?<![a-z-]){re.escape(s)}(?![a-z-])", shown))
    assert not missing, f"switches the help text leaves out: {missing}"
    assert not [line for line in shown.splitlines() if line.startswith("#")], (
        "the comment marks are not part of the text")


def test_a_help_request_after_the_double_dash_is_not_one(tmp_path) -> None:
    """After ``--`` every argument is a test target, ``--help`` too."""
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, "tests/test_quick.py", "--", "--help")
    assert "Usage:\n" not in done.stdout
    assert (repo / ".ci").exists(), "a run started, as asked"


def test_pytest_help_prints_pytests_own_and_starts_nothing(tmp_path) -> None:
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, "--pytest-help")
    assert done.returncode == 0, done.stderr
    assert "usage: pytest" in done.stdout or "positional arguments" in done.stdout
    assert "--junit-xml" in done.stdout
    assert not (repo / ".ci").exists()


# --------------------------------------------------------------------------
# A run ends with its shell.

def test_setpriv_is_here() -> None:
    """Without it the run is started as before and nothing below holds."""
    assert shutil.which("setpriv"), "util-linux's setpriv is not installed"


@pytest.mark.parametrize("sent, workers, selected", [
    (signal.SIGTERM, "-n0", False),
    (signal.SIGKILL, "-n2", False),
    (signal.SIGTERM, "-n2", True),
])
def test_killing_the_shell_ends_pytest_and_frees_the_lock(
        tmp_path, sent: signal.Signals, workers: str, selected: bool) -> None:
    repo = _repo(tmp_path)
    if selected:
        # A self-selected run: the changed test file is what it selects.
        (repo / "tests" / "test_sleeper.py").write_text(SLEEPER + "\n# changed\nX = 1\n")
        _commit(repo)
    run = _Run(repo, tmp_path, workers, *(() if selected else ("tests/test_sleeper.py",)))
    try:
        assert run.processes(), "the fixture's test is not running"
        os.kill(run.shell.pid, sent)
        # The master is signalled at once. A worker ends by itself when its
        # channel to the master closes: it waits 5 s, sends itself SIGINT, and
        # exits after 10 s more if that did nothing, which is the case when
        # SIGINT is ignored (a run started in the background). So up to 15 s
        # by design, and more on a busy machine: 15 s was too short here.
        assert _until(lambda: not run.processes(), 90), (
            f"still running after the shell was sent {sent.name}: {run.processes()}")
        again = None
        for _ in range(60):
            again = _smart_test(repo, tmp_path, "tests/test_quick.py")
            if "already running" not in again.stderr:
                break
            time.sleep(0.5)
        assert again is not None and "already running" not in again.stderr, again.stderr
        assert again.returncode == 0, again.stdout + again.stderr
    finally:
        run.end()


def test_a_refused_run_names_the_processes_that_hold_the_lock(tmp_path) -> None:
    repo = _repo(tmp_path)
    run = _Run(repo, tmp_path, "-n0", "tests/test_sleeper.py")
    try:
        refused = _smart_test(repo, tmp_path, "tests/test_quick.py")
        assert refused.returncode == 1
        said = refused.stderr
        assert "already running" in said
        named = {int(pid) for pid in re.findall(r"\b\d+\b", said)}
        assert {run.shell.pid, run.test_pid} <= named, said
        assert f"kill {run.shell.pid}" in said, "how to stop it"
    finally:
        run.end()


def test_a_killed_runs_pid_file_is_not_believed(tmp_path) -> None:
    """SIGKILL leaves the pid file. The lock is free, so the next run starts."""
    repo = _repo(tmp_path)
    (repo / ".ci").mkdir()
    (repo / ".ci" / ".smart-test.lock.pid").write_text("1\n")
    done = _smart_test(repo, tmp_path, "tests/test_quick.py")
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("selected", [False, True])
def test_a_finished_run_leaves_no_pid_file(tmp_path, selected: bool) -> None:
    repo = _repo(tmp_path)
    if selected:
        (repo / "tests" / "test_quick.py").write_text(QUICK + "\nX = 1\n")
        _commit(repo)
    done = _smart_test(repo, tmp_path, *(() if selected else ("tests/test_quick.py",)))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout
    assert not (repo / ".ci" / ".smart-test.lock.pid").exists()


def test_the_script_sets_one_exit_trap() -> None:
    """A second ``trap ... EXIT`` replaces the first: what the first removed
    (the pid file) is then left behind."""
    traps = re.findall(r"^\s*trap .* EXIT\s*$", _TEXT, re.MULTILINE)
    assert len(traps) == 1, traps
