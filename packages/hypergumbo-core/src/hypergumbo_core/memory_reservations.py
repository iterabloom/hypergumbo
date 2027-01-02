# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the other runs of this user will still take, and a place to say what this one will.

``memory_forecast`` compares what a run needs with the memory that is free now.
A run that has just started has taken little of what it will need, so two runs
that each fit alone can run out together. Each run therefore writes down what
it expects to take, and a later one counts that as gone.

THE FILE is ``$XDG_STATE_HOME/hypergumbo/runs.json``: one entry for each run
that is going. :func:`settle` reads it, decides and writes this run's entry
under one lock, so two runs starting together cannot both take the same room.

AN ENTRY COUNTS while its process lives. It names the process by number and
start time, so an entry left by a killed run counts for nothing, also when the
number has been given to another program. What it counts for is the expected
peak less what the run and its child processes hold already, which the free
memory shows.

TWO STAGES. While a type checker runs, a survey holds several times what it
holds afterwards (13 GB, then 4, on hypergumbo's own repository). An entry has
a peak for each, and :func:`checkers_done` moves it to the second.

ONE ENTRY FOR A TREE OF PROCESSES. A run started by another that has an entry
(a test run that makes surveys) writes none: the outer one covers it. Nor does
it count the outer one against itself.

NEVER IN THE WAY. A file that cannot be read, written or locked within two
seconds leaves the run as it would be without this module. It then starts
unseen by others. So does one in a container or under another user.

WHAT IS KEPT. ``finished_runs.jsonl`` beside it has a line for each of the last
:data:`KEPT_RUNS` surveys: sizes, estimate, seconds in each stage, no name or
path. It is there to learn whether a duration can be forecast. Nothing reads
it yet.

FOR SCRIPTS: ``python -m hypergumbo_core.memory_reservations spoken`` prints the
MB the runs that are going will still take, and ``hold PID MB WHAT`` writes an
entry for a process.
"""
from __future__ import annotations

import functools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, TypeVar, cast

from . import memory_headroom
from .safety_zones import user_state_update

#: How many finished surveys are remembered.
KEPT_RUNS = 500

CHECKING, AFTER = "type checker running", "running"

PROC = Path("/proc")
_PAGE_MB = (os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096) / 1_048_576


class Entry(NamedTuple):
    """One run that is going."""

    pid: int
    #: The process's start time, in the kernel's ticks since boot.
    born: int
    #: What it is, for a person: ``survey of /path``.
    what: str
    #: When it was written, in seconds since the epoch.
    since: float
    stage: str
    #: The expected peak while a type checker runs, and after, in MB.
    checking_mb: int
    after_mb: int

    @property
    def peak_mb(self) -> int:
        """The most it will take from now on."""
        return max(self.checking_mb, self.after_mb) if self.stage == CHECKING else self.after_mb


class InTheWay(NamedTuple):
    """Another run, and what it still has to take and has taken, in MB."""

    entry: Entry
    untaken_mb: int
    taken_mb: int

    def __str__(self) -> str:
        minutes = int((time.time() - self.entry.since) / 60)
        return (f"{self.entry.what} (process {self.entry.pid}), {self.entry.stage}, "
                f"going for {minutes} min")


class _Process(NamedTuple):
    parent: int
    born: int
    held_mb: float


class _Run:
    """What this process holds: its entry, if it wrote one, and its clock."""

    def __init__(self, entry: Entry, facts: Mapping[str, Any], written: bool) -> None:
        self.entry, self.facts, self.written = entry, facts, written
        self.started = time.monotonic()
        self.checked: Optional[float] = None


_mine: Optional[_Run] = None


def state_path(env: Optional[Mapping[str, str]] = None) -> Path:
    """``$XDG_STATE_HOME/hypergumbo/runs.json``, or the XDG default."""
    base = (os.environ if env is None else env).get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local" / "state") / "hypergumbo" / "runs.json"


def _processes() -> Dict[int, _Process]:
    """Every process that is running: its parent, start time and memory."""
    found: Dict[int, _Process] = {}
    for stat in PROC.glob("[0-9]*/stat"):
        try:
            # The second field is the program's name in brackets, and may hold both.
            fields = stat.read_text(errors="replace").rpartition(")")[2].split()
            found[int(stat.parent.name)] = _Process(int(fields[1]), int(fields[19]), int(fields[21]) * _PAGE_MB)
        except (OSError, ValueError, IndexError):  # pragma: no cover - it ended while we looked
            continue
    return found


def _tree_mb(pid: int, processes: Mapping[int, _Process]) -> int:
    """What a process and everything it started hold."""
    children: Dict[int, List[int]] = {}
    for one, process in processes.items():
        children.setdefault(process.parent, []).append(one)
    total, left = 0.0, [pid]
    while left:
        one = left.pop()
        total += processes[one].held_mb
        left.extend(children.get(one, ()))
    return round(total)


def _ancestors(pid: int, processes: Mapping[int, _Process]) -> Set[int]:
    found: Set[int] = set()
    while pid in processes and pid not in found:
        found.add(pid)
        pid = processes[pid].parent
    return found


def _read(text: str) -> List[Entry]:
    """The entries of the file; none when it is not what this module writes."""
    try:
        return [Entry(**one) for one in json.loads(text)["runs"]] if text else []
    except (ValueError, TypeError, KeyError):
        return []


def _written(entries: Sequence[Entry]) -> str:
    return json.dumps({"runs": [one._asdict() for one in entries]}, indent=1)


def settle(decide: "Callable[[List[InTheWay]], Optional[Entry]]") -> bool:
    """Ask ``decide`` with the other runs that are going, and write the entry it returns.

    ``decide`` runs while no other run can decide; what it raises is passed on
    and nothing is written. True when this process now has an entry. False
    when a run around it has one, when ``decide`` returned none, or when the
    file could not be used: ``decide`` has then been asked with no other run.
    """
    asked = written = False

    def change(text: str) -> str:
        nonlocal asked, written
        processes = _processes()
        live = [one for one in _read(text) if one.pid in processes and processes[one.pid].born == one.born]
        around = _ancestors(os.getpid(), processes)
        others = []
        for one in live:
            if one.pid not in around:
                taken = _tree_mb(one.pid, processes)
                others.append(InTheWay(one, max(0, one.peak_mb - taken), taken))
        asked = True
        entry = decide(others)
        covered = any(one.pid in around and one.pid != os.getpid() for one in live)
        if entry is not None and not covered and entry.pid in processes:
            written = True
            live = [one for one in live if one.pid != entry.pid] + [
                entry._replace(born=processes[entry.pid].born)]
        return _written(live)

    try:
        user_state_update(state_path(), change)
    except (OSError, ImportError):
        written = False
    if not asked:
        decide([])
    return written


def _rewrite(change: "Callable[[Entry], Optional[Entry]]") -> None:
    """Change or remove this process's entry."""
    def changed(text: str) -> str:
        entries = [change(one) if one.pid == os.getpid() else one for one in _read(text)]
        return _written([one for one in entries if one is not None])

    try:
        user_state_update(state_path(), changed)
    except (OSError, ImportError):
        pass  # the process's end says the same


def entry_for_this_process(what: str, checking_mb: int, after_mb: int) -> Entry:
    """For ``settle`` to write. Its start time is filled in there."""
    return Entry(
        os.getpid(), 0, what, time.time(), CHECKING if checking_mb else AFTER, checking_mb, after_mb)


def held(entry: Entry, facts: Mapping[str, Any], *, written: bool) -> None:
    """Start this run's clock. ``facts`` are the sizes that go with its
    durations; ``written`` is what ``settle`` answered."""
    global _mine
    _mine = _Run(entry, facts, written)


def checkers_done() -> None:
    """The last type checker has ended: from here on the run needs less."""
    run = _mine
    if run is None or run.entry.stage != CHECKING:
        return
    run.entry = run.entry._replace(stage=AFTER)
    run.checked = time.monotonic()
    if run.written:
        _rewrite(lambda one: one._replace(stage=AFTER))


def _released(finished: bool) -> None:
    global _mine
    run, _mine = _mine, None
    if run is None:
        return
    if run.written:
        _rewrite(lambda one: None)
    now = time.monotonic()
    line = json.dumps({
        **run.facts, "finished": finished, "seconds": round(now - run.started, 1),
        "checking_seconds": round(run.checked - run.started, 1) if run.checked else None})
    try:
        user_state_update(
            state_path().with_name("finished_runs.jsonl"),
            lambda text: "\n".join([*text.splitlines()[1 - KEPT_RUNS:], line, ""]))
    except (OSError, ImportError):
        pass


_Fn = TypeVar("_Fn", bound=Callable[..., Any])


def released_at_the_end(fn: _Fn) -> _Fn:
    """What ``fn`` holds is given back when it ends, however it ends. A call
    inside another one's leaves that to the outer one."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        outer = _mine
        finished = False
        try:
            result = fn(*args, **kwargs)
            finished = True
            return result
        finally:
            if outer is None:
                _released(finished)
    return cast(_Fn, wrapper)


def room_mb(others: Sequence[InTheWay]) -> "Optional[tuple[int, int]]":
    """What a new run may take, in MB: beside these, and if they had all ended.
    None when it is not known."""
    available = memory_headroom.available_memory_mb()
    if available is None:
        return None
    free = available - max(0, memory_headroom.MIN_AVAILABLE_MB)
    return (max(0, free - sum(one.untaken_mb for one in others)),
            max(0, free + sum(one.taken_mb for one in others)))


def others_going() -> List[InTheWay]:
    """The user's other runs, for a caller that starts none itself."""
    seen: List[InTheWay] = []

    def note(others: List[InTheWay]) -> Optional[Entry]:
        seen.extend(others)
        return None

    settle(note)
    return seen


def main(argv: Sequence[str]) -> int:
    """``spoken`` and ``hold PID MB WHAT`` (module docstring)."""
    if list(argv) == ["spoken"]:
        print(sum(one.untaken_mb for one in others_going()))
        return 0
    if len(argv) == 4 and argv[0] == "hold" and argv[1].isdigit() and argv[2].isdigit():
        entry = Entry(int(argv[1]), 0, argv[3], time.time(), AFTER, 0, int(argv[2]))
        return 0 if settle(lambda _others: entry) else 1
    print("usage: memory_reservations spoken | hold PID MB WHAT", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - the scripts' way in
    sys.exit(main(sys.argv[1:]))
