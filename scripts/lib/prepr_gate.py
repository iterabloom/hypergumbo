# SPDX-License-Identifier: AGPL-3.0-or-later
"""The test gate's Python side: a survey tree waits for a pre-PR run; a graph rebuild gives way.

``scripts/lib/test-gate.sh`` is the gate (its header says why it exists and how the two
locks work): a pre-PR run (``scripts/prepr``) holds ``gate`` EXCLUSIVE in
``<git common dir>/hypergumbo-test-gate/`` for its whole life; a guarded run passes a
turnstile (``gate`` shared, then ``runs`` shared, then ``gate`` released on its own
descriptor) and holds ``runs`` shared while it runs, which is what the pre-PR run's start
barrier waits for. This module is the same turnstile for the two Python callers:

* ``measure-arms survey`` calls :func:`pass_gate` before each tree and holds the returned
  descriptor while the tree's analysis runs (the analysis inherits it through ``pass_fds``,
  so a survey killed mid-tree still holds a pre-PR run off while its analysis lives). A
  survey of a real repository takes gigabytes for minutes, and two of the recorded slow
  pre-PR runs had surveys beside them.
* ``coverage-select graph-rebuild`` asks :func:`pre_pr_run` after its settle and does not
  start (4 GB for minutes) while one is going: a rebuild beside the typed self-map is how
  that map was killed for memory.

UNLIKE THE SHELL SIDE, NO OWN-CHECKOUT CASE: a survey waits for ANY pre-PR run of the
repository, its own checkout's included, and a rebuild gives way to any. A pre-PR run
never starts either itself, so nothing of its own is held back. The shell side's case 3
holds here too: a survey a test started inside an admitted run (a process above it holds
``runs``) does not wait (:func:`in_a_run`). The state file (pid,
checkout, step) is shown only when its pid holds the gate, read from the kernel
(:func:`holds`: the descriptor's link and its ``fdinfo`` lock line), as the shell side does.

THE WAIT polls (``LOCK_SH | LOCK_NB`` every two seconds): Python's ``flock`` has no timeout,
and flock has no writer preference anyway, so queueing in the kernel would buy nothing.
Its bounds are the shell side's seams, ``HG_TEST_GATE_GIVE_UP`` (default 3 h) and
``HG_TEST_GATE_NOTE_EVERY`` (default 600 s), each a positive whole number of seconds;
no value turns the wait off.
"""
from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

GIVE_UP_DEFAULT = 10800
NOTE_DEFAULT = 600


def _to_stderr(line: str) -> None:
    """Where a waiting run says so: stderr, as the shell side does."""
    print(line, file=sys.stderr)


class GaveUp(Exception):
    """The bound passed with a pre-PR run still going; nothing ran."""


class GitFailed(ValueError):
    """git failed in the checkout for another reason than "not a git repository": a broken
    environment, neither waited for nor run through."""


def gate_dir(checkout: Path) -> Optional[Path]:
    """``<git common dir>/hypergumbo-test-gate`` of the repository ``checkout`` is in; None
    only when git says it is not a git repository. Asked with EVERY ``GIT_*`` variable
    removed (a git hook sets ``GIT_DIR`` and its kin; ``GIT_CONFIG_COUNT`` or
    ``GIT_CONFIG_PARAMETERS`` can break the command): the gate belongs to the checkout.
    Raises :class:`GitFailed` with git's message on any other failure."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(checkout), "rev-parse",  # noqa: S607 - git from PATH, as every script here
         "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, env=env)
    common = proc.stdout.strip()
    if proc.returncode == 0 and common:
        return Path(common) / "hypergumbo-test-gate"
    if "not a git repository" in proc.stderr:
        return None
    message = (proc.stderr.strip().splitlines() or ["no message"])[0]
    raise GitFailed(f"git fails in {checkout}, so the test gate cannot be found: {message}; "
                    "fix the environment (nothing ran)")


def seconds(name: str, default: int) -> int:
    """A seam's value: ``default`` when unset, else a positive whole number."""
    value = os.environ.get(name, "")
    if not value:
        return default
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError(f"{name}={value}: a positive whole number of seconds "
                         "(no value turns the wait off)")
    return int(value)


def span(seconds_: float) -> str:
    """A length of time in words: "3 h", "47 min", "12 s" (the shell side's)."""
    whole = int(seconds_)
    if whole >= 3600 and whole % 3600 == 0:
        return f"{whole // 3600} h"
    return f"{whole // 60} min" if whole >= 60 else f"{whole} s"


def holds(pid: object, path: Path, kinds: tuple[str, ...] = ("WRITE",)) -> bool:
    """Whether process ``pid`` holds a flock of one of ``kinds`` on ``path``: one of its
    descriptors IS the file (``/proc/<pid>/fd/<n>`` reads its canonical path) and that
    descriptor's ``fdinfo`` has a ``lock:`` line of that kind. Never by the device and inode
    ``/proc/locks`` prints: on overlayfs and btrfs they are not the numbers ``stat`` gives.
    A process that cannot be read holds nothing here (the caller then waits)."""
    pattern = re.compile(rf"^lock:.*FLOCK +ADVISORY +({'|'.join(kinds)}) ", re.M)
    try:
        want = os.path.realpath(path, strict=True)
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                if (os.readlink(f"/proc/{pid}/fd/{fd}") == want
                        and pattern.search(Path(f"/proc/{pid}/fdinfo/{fd}").read_text())):
                    return True
            except OSError:  # closed between the listing and the read
                continue
    except OSError:
        pass
    return False


def _parent(pid: int) -> int:
    """The parent of ``pid`` (0 when it cannot be read); the command name may hold ") "."""
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return 0


def in_a_run(runs: Path) -> bool:
    """Whether a process above this one holds a lock on ``runs``: this was started (by a
    test) inside a run that already passed the gate, and waiting would stall that run and,
    through it, the pre-PR run's start barrier (the shell side's case 3)."""
    pid = _parent(os.getpid())
    while pid > 1:
        if holds(pid, runs, ("READ", "WRITE")):
            return True
        pid = _parent(pid)
    return False


def _state(directory: Path) -> dict[str, str]:
    """The state file's keys (empty when it cannot be read)."""
    try:
        return dict(line.split("=", 1) for line in
                    (directory / "state").read_text().splitlines() if "=" in line)
    except OSError:
        return {}


def _verified_pid(directory: Path) -> Optional[str]:
    """The state file's pid when that process holds the gate, read from the kernel."""
    pid = _state(directory).get("pid")
    return pid if pid and holds(pid, directory / "gate") else None


def describe(directory: Path) -> str:
    """The state file's account of the pre-PR run when its pid holds the gate."""
    state = _state(directory)
    if _verified_pid(directory) and "checkout" in state and "step" in state:
        return (f"the pre-PR run of {state['checkout']} (pid {state['pid']}, at "
                f"\"{state['step']}\")")
    return "a pre-PR run of this repository"


def _held(gate: int) -> bool:
    """Whether the gate is held exclusive (a pre-PR run); leaves it unlocked by us."""
    try:
        fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(gate, fcntl.LOCK_UN)
    return False


def pre_pr_run(checkout: Path) -> Optional[str]:
    """What has the machine when a pre-PR run of the repository holds the gate, else None."""
    try:
        directory = gate_dir(checkout)
    except GitFailed:  # the rebuild's own git calls fail the same way and say so
        return None
    if directory is None or not (directory / "gate").exists():
        return None
    gate = os.open(directory / "gate", os.O_RDWR)
    try:
        return describe(directory) if _held(gate) else None
    finally:
        os.close(gate)


def pass_gate(checkout: Path, who: str, *, say: Callable[[str], None] = _to_stderr,
              sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> Optional[int]:
    """The turnstile. Returns the descriptor of ``runs``, held shared (the caller closes it
    when its run ends), or None when ``checkout`` is in no repository or a process above
    this one holds ``runs`` (:func:`in_a_run`). Raises
    :class:`GaveUp` after ``HG_TEST_GATE_GIVE_UP`` seconds with the gate still held."""
    directory = gate_dir(checkout)
    if directory is None:
        say(f"{who}: {checkout} is in no git repository: this waits for no pre-PR run")
        return None
    give_up = seconds("HG_TEST_GATE_GIVE_UP", GIVE_UP_DEFAULT)
    note = seconds("HG_TEST_GATE_NOTE_EVERY", NOTE_DEFAULT)
    directory.mkdir(parents=True, exist_ok=True)
    gate = os.open(directory / "gate", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        began = clock()
        said = ""
        seen: Optional[str] = None
        last_note = began
        while True:
            try:
                fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            if in_a_run(directory / "runs"):
                return None
            now = clock()
            what = describe(directory)
            seen = _verified_pid(directory) or seen
            if not said:
                say(f"{who}: WAITING: {what} has the machine. This starts by itself when it "
                    f"ends; it gives up after {span(give_up)} (exit 75). Run this command in the "
                    "background (a foreground call is cut at 600 s) and keep writing code "
                    "meanwhile; do not kill either run.")
                said, last_note = what, now
            elif what != said and now - last_note >= note:
                say(f"{who}: still waiting: {what}")
                said, last_note = what, now
            if now - began >= give_up:
                raise GaveUp(f"{who}: GAVE UP after {span(give_up)}: {what} is still going; "
                             "nothing ran; run this again later, in the background")
            sleep(min(2.0, give_up - (now - began)))
        if said:
            state = _state(directory)
            ended = ("gave way (REFUSED at its start: the runs it waited for were still going)"
                     if seen and state.get("pid") == seen and state.get("step") == "gave way"
                     else "ended")
            say(f"{who}: the pre-PR run {ended}; waited {span(clock() - began)}; starting")
        runs = os.open(directory / "runs", os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(runs, fcntl.LOCK_SH)
        fcntl.flock(gate, fcntl.LOCK_UN)
        return runs
    finally:
        os.close(gate)
