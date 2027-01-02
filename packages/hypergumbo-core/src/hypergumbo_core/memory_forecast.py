# SPDX-License-Identifier: AGPL-3.0-or-later
"""Will this run fit in the memory that is free? Asked once, before any analysis.

``memory_headroom`` stops a run whose memory is running out. By then minutes of
work are lost, and an outside indexer (scip-python) has already taken what
other programs needed. This module answers first, from file sizes alone: it
opens no file, and reads no more than the run's file index already holds.

THE ESTIMATE, in MB, with S the megabytes of source in the run's file index:

* the analysis: ``150 + 70 * S``;
* the type checkers that will run: at least 1000, and 260 for each megabyte in
  their languages (170 for scip-typescript), added up, since they run at the
  same time.
  One that reads an index given with ``--scip-index`` runs no program, so it
  is not counted.

THE CHANCE OF RUNNING OUT. The estimate was compared with the measured peak of
whole surveys on one Linux machine (``_MEASURED``). Each measured survey says
"a run needs this many times its estimate". The chance is the share of them
that would not have fitted here, each blurred by 10% so that one survey just
below the line and one just above it do not count as opposite answers. The
estimate is meant to be high rather than low: no measured survey needed more
than 1.09 times it, and some with type checkers needed a third.

THE REFUSAL. At :data:`REFUSE_AT` or more, :class:`RunWouldNotFitError` is
raised before any file is analysed. It is a ``MemoryPressureError``, so the
command line ends with its exit code 75, and a caller of ``run_survey`` or
``run_all_analyzers`` can catch it. ``--force-heavy``, or
``HYPERGUMBO_FORCE_HEAVY=1`` for a caller with no command line, runs anyway. A
type checker is never left out to make a run fit: whoever asked for one would
believe it had run.

OTHER RUNS. What the user's other runs will still take counts as gone
(``memory_reservations``). A run that one of them keeps out is told which one.
With ``--wait-for-memory``, or ``HYPERGUMBO_WAIT_FOR_MEMORY=1``, it waits for
that run instead; a run that would not fit alone either is refused at once.

NOT KNOWN, and so not refused: a machine whose free memory cannot be read (not
Linux). NOT MEASURED: scip-go, scip-java and rust-analyzer, which are counted
like the two that were; the reading of a supplied index; a number of
processors other than six; what another program takes after the run has
started.
"""
from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path
from statistics import NormalDist
from typing import Callable, Collection, Iterable, List, NamedTuple, Optional, Sequence

from . import memory_reservations
from .memory_headroom import MemoryPressureError, format_headroom
from .memory_reservations import InTheWay

#: Runs whatever the estimate says, for a caller with no command line.
FORCE_ENV_VAR = "HYPERGUMBO_FORCE_HEAVY"

#: Waits for another run of hypergumbo that is in the way.
WAIT_ENV_VAR = "HYPERGUMBO_WAIT_FOR_MEMORY"

#: How often a waiting run looks again, in seconds.
WAIT_S = 5.0

#: The chance of running out from which a run is refused.
REFUSE_AT = 0.10

#: The languages of each type checker.
_CHECKED: "dict[str, tuple[str, ...]]" = {
    "rust_analyzer": ("rust",),
    "scip_go": ("go",),
    "scip_java": ("java", "kotlin"),
    "scip_python": ("python",),
    "scip_typescript": ("javascript", "typescript"),
}

#: What a type checker takes for a megabyte of source, where it is not 260.
_MB_PER_MB = {"scip_typescript": 170}

#: The passes that start one.
TYPE_CHECKERS = frozenset(_CHECKED)

#: Measured peak / estimate of whole surveys, without and with type checkers.
_MEASURED: "dict[bool, tuple[float, ...]]" = {
    False: (
        0.33, 0.33, 0.35, 0.42, 0.43, 0.55, 0.56, 0.57, 0.59, 0.60, 0.60, 0.61, 0.66, 0.67, 0.67,
        0.69, 0.70, 0.70, 0.71, 0.72, 0.79, 0.81, 0.81, 0.81, 0.83, 0.89, 0.89, 0.90, 0.93, 0.94,
        0.94, 0.98, 1.08,
    ),
    True: (
        0.30, 0.30, 0.33, 0.36, 0.44, 0.47, 0.49, 0.52, 0.52, 0.64, 0.65, 0.80, 0.84, 0.85, 1.01,
        1.02, 1.03, 1.09,
    ),
}

#: How much one measured survey is blurred (a standard deviation, as a share).
_BLUR = NormalDist(0.0, 0.10)

_MB = 1_000_000


class Forecast(NamedTuple):
    """What a run is expected to need, and how likely that is too much."""

    #: The estimate, in MB.
    estimate_mb: int
    #: What the run may take before the guard between files stops it, in MB.
    room_mb: int
    #: The chance, 0 to 1, that the run needs more than that.
    chance: float
    #: The type checkers that will run.
    checkers: "tuple[str, ...]"
    #: The estimate without them.
    without_checkers_mb: int
    #: The other runs, when this one would fit if they were not there.
    in_the_way: "tuple[InTheWay, ...]" = ()


class RunWouldNotFitError(MemoryPressureError):
    """A run refused before it started: it would probably run out of memory."""

    def __init__(self, forecast: Forecast) -> None:
        self.forecast = forecast
        super().__init__(
            _explained(forecast), available_mb=forecast.room_mb,
            threshold_mb=forecast.estimate_mb, phase="before the run",
        )


def _explained(forecast: Forecast) -> str:
    low, high = (forecast.estimate_mb * of for of in _middle(bool(forecast.checkers)))
    checkers = " and ".join(name.replace("_", "-") for name in forecast.checkers)
    lines = [
        f"This run has {_odds(forecast.chance)} of running out of memory.",
        f"  It can use {format_headroom(forecast.room_mb)}; most runs of this size need "
        f"{format_headroom(int(low))} to {format_headroom(int(high))}"
        + (f", most of it for {checkers}." if checkers else "."),
        *(f"  In the way: {other}; it may still take {format_headroom(other.untaken_mb)}."
          for other in forecast.in_the_way),
        *([f"  To wait for it: --wait-for-memory, or {WAIT_ENV_VAR}=1."] if forecast.in_the_way else []),
        f"  To run it anyway: --force-heavy, or {FORCE_ENV_VAR}=1.",
    ]
    if checkers and forecast.without_checkers_mb < forecast.room_mb:
        lines.append(
            f"  Without type checkers (--backend tree-sitter) it needs about "
            f"{format_headroom(forecast.without_checkers_mb)}, and its results are less precise.")
    return "\n".join(lines)


def _odds(chance: float) -> str:
    """``about a 30% chance``; never 0% or 100%, which no estimate knows."""
    shown = min(95, max(5, 5 * round(chance * 20)))
    return f"{'more than' if chance > 0.95 else 'about'} a {shown}% chance"


def _middle(checkers: bool) -> "tuple[float, float]":
    """What the middle eight of ten measured surveys needed, as a share of the estimate."""
    measured = sorted(_MEASURED[checkers])
    cut = len(measured) // 10
    return measured[cut], measured[-1 - cut]


def chance_of_running_out(estimate_mb: float, room_mb: float, *, checkers: bool) -> float:
    """The share of the measured surveys that would not have fitted (module docstring)."""
    if room_mb <= 0:
        return 1.0
    needed = _MEASURED[checkers]
    return sum(
        _BLUR.cdf(math.log(of * estimate_mb / room_mb)) for of in needed
    ) / len(needed)


def _source_mb(files: Iterable[Path], most_files: Optional[int]) -> "dict[str, float]":
    """Megabytes of source by language; the largest ``most_files`` of each, when given."""
    from .taxonomy import SOURCE_EXTENSIONS

    language_of = {
        pattern[1:]: language for language, patterns in SOURCE_EXTENSIONS.items()
        for pattern in patterns if pattern.startswith("*.")
    }
    sizes: "dict[str, list[int]]" = {}
    for path in files:
        language = language_of.get(path.suffix.lower())
        if language is None:
            continue
        try:
            sizes.setdefault(language, []).append(os.stat(path).st_size)
        except OSError:
            continue  # gone since the index was built: the run will not read it either
    return {
        language: sum(sorted(found, reverse=True)[:most_files]) / _MB
        for language, found in sizes.items()
    }


def estimate_mb(
    source_mb: "dict[str, float]", checked_mb: "dict[str, float]",
) -> "tuple[float, float]":
    """The estimate without type checkers, and with them: ``checked_mb`` is the
    source each one reads."""
    plain = 150 + 70 * sum(source_mb.values())
    if not any(checked_mb.values()):
        return plain, plain
    return plain, max(plain, 1000 + sum(
        _MB_PER_MB.get(name, 260) * size for name, size in checked_mb.items()))


class _Need(NamedTuple):
    """What the sizes of a run's files say it needs."""

    source_mb: float
    checked_mb: float
    checkers: "tuple[str, ...]"
    without_checkers_mb: float
    estimate_mb: float


def _need(files: Iterable[Path], backends: Collection[str], max_files: Optional[int]) -> _Need:
    files = list(files)
    whole = _source_mb(files, None)
    by_checker = {
        name: sum(whole.get(language, 0.0) for language in _CHECKED[name])
        for name in sorted(backends)
    }
    source = whole if max_files is None else _source_mb(files, max_files)
    checked = sum(by_checker.values())
    return _Need(
        sum(source.values()), checked, tuple(name for name, size in by_checker.items() if size),
        *estimate_mb(source, by_checker))


def _against(need: _Need, others: Sequence[InTheWay]) -> Optional[Forecast]:
    """The need beside what is free and what ``others`` will take."""
    rooms = memory_reservations.room_mb(others)
    if rooms is None:
        return None
    chance, alone = (
        chance_of_running_out(need.estimate_mb, mb, checkers=bool(need.checkers))
        for mb in rooms)
    return Forecast(
        estimate_mb=round(need.estimate_mb), room_mb=rooms[0], chance=chance,
        checkers=need.checkers, without_checkers_mb=round(need.without_checkers_mb),
        in_the_way=tuple(others) if chance >= REFUSE_AT > alone else ())


def forecast(
    files: Iterable[Path], backends: Collection[str], *, max_files: Optional[int] = None,
    others: Sequence[InTheWay] = (),
) -> Optional[Forecast]:
    """What a run over ``files`` with these type checkers needs; None when the
    free memory is not known. ``max_files`` bounds the analyzers, not the
    checkers; ``others`` are the runs beside it."""
    return _against(_need(files, backends, max_files), others)


def _asked_for(variable: str) -> bool:
    from .backend_selection import TRUTHY_VALUES

    return os.environ.get(variable, "").strip().lower() in TRUTHY_VALUES


def _say(line: str) -> None:
    print(f"hypergumbo: {line}", file=sys.stderr)


def _settled(
    decide: "Callable[[List[InTheWay]], memory_reservations.Entry]", sleep: Optional[Callable[[float], None]],
) -> bool:
    """``settle(decide)``, asked again while another run is in the way, when
    there is a ``sleep`` to wait with."""
    waited = False
    while True:
        try:
            written = memory_reservations.settle(decide)
        except RunWouldNotFitError as refused:
            if sleep is None or not refused.forecast.in_the_way:
                raise
            if not waited:
                _say("waiting for memory. " + "; ".join(str(one) for one in refused.forecast.in_the_way))
            waited = True
            sleep(WAIT_S)
        else:
            if waited:
                _say("there is room now: starting")
            return written


def why_not_now(repo_root: Path) -> "tuple[Optional[str], Optional[Forecast]]":
    """Why a survey of ``repo_root`` would be refused now, None when it would
    not be, and the forecast. For a script that starts many: nothing is run
    and nothing is written down."""
    from .backend_selection import resolved_backend_set
    from .discovery import DEFAULT_EXCLUDES, FileIndex

    files = FileIndex.build(repo_root, excludes=list(DEFAULT_EXCLUDES)).all_files()
    seen = forecast(
        files, resolved_backend_set(repo_root=repo_root), others=memory_reservations.others_going())
    return (_explained(seen) if seen is not None and seen.chance >= REFUSE_AT else None), seen


def refuse_if_too_heavy(
    repo_root: Path, files: Iterable[Path], *, max_files: Optional[int] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Raise :class:`RunWouldNotFitError` when the run would probably run out
    of memory, unless the user said to run it anyway; else write down what it
    will take, for the runs that come after (``memory_reservations``)."""
    from .backend_selection import resolved_backend_set
    from .supplied_index import supplied_backends

    launched = set(resolved_backend_set(repo_root=repo_root)) - supplied_backends(repo_root)
    need = _need(files, launched, max_files)
    entry = memory_reservations.entry_for_this_process(
        f"hypergumbo on {repo_root.resolve()}",
        round(need.estimate_mb) if need.checkers else 0, round(need.without_checkers_mb))
    forced = _asked_for(FORCE_ENV_VAR)

    def decide(others: List[InTheWay]) -> memory_reservations.Entry:
        seen = _against(need, others)
        if seen is not None and seen.chance >= REFUSE_AT and not forced:
            raise RunWouldNotFitError(seen)
        return entry

    written = _settled(decide, sleep if _asked_for(WAIT_ENV_VAR) else None)
    memory_reservations.held(entry, {
        "source_mb": round(need.source_mb, 2), "checked_mb": round(need.checked_mb, 2),
        "checkers": list(need.checkers), "estimate_mb": round(need.estimate_mb),
        "processors": os.cpu_count()}, written=written)
