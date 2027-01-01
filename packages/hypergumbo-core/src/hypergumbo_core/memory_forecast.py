# SPDX-License-Identifier: AGPL-3.0-or-later
"""Will this run fit in the memory that is free? Asked once, before any analysis.

``memory_headroom`` stops a run whose memory is running out. By then minutes of
work are lost, and an outside indexer (scip-python) has already taken what
other programs needed. This module answers first, from file sizes alone: it
opens no file, and reads no more than the run's file index already holds.

THE ESTIMATE, in MB, with S the megabytes of source in the run's file index:

* the analysis: ``150 + 70 * S``;
* the language model of the sketch's configuration extract, where its
  libraries are installed: at least ``1750 + 35 * S`` with its weights, and
  ``1000 + 35 * S`` without them (the libraries load before the weights are
  looked for);
* the type checkers that will run: at least ``1000 + 260 * P``, with P the
  megabytes in their languages, added up, since they run at the same time.

THE CHANCE OF RUNNING OUT. The estimate was compared with the measured peak of
whole surveys on one Linux machine (``_MEASURED``). Each measured survey says
"a run needs this many times its estimate". The chance is the share of them
that would not have fitted here, each blurred by 10% so that one survey just
below the line and one just above it do not count as opposite answers. The
estimate is meant to be high rather than low: no measured survey needed more
than 1.03 times it, and two with type checkers needed 0.41.

THE REFUSAL. At :data:`REFUSE_AT` or more, :class:`RunWouldNotFitError` is
raised before any file is analysed. It is a ``MemoryPressureError``, so the
command line ends with its exit code 75, and a caller of ``run_survey`` or
``run_all_analyzers`` can catch it. ``--force-heavy``, or
``HYPERGUMBO_FORCE_HEAVY=1`` for a caller with no command line, runs anyway. A
type checker is never left out to make a run fit: whoever asked for one would
believe it had run.

NOT KNOWN, and so not refused: a machine whose free memory cannot be read (not
Linux). NOT MEASURED: scip-go, scip-java and rust-analyzer, which are counted
like the two that were; a number of processors other than six; what another
program takes after the run has started.
"""
from __future__ import annotations

import importlib.util
import math
import os
from pathlib import Path
from statistics import NormalDist
from typing import Collection, Iterable, NamedTuple, Optional

from . import memory_headroom
from .memory_headroom import MemoryPressureError, format_headroom

#: Runs whatever the estimate says, for a caller with no command line.
FORCE_ENV_VAR = "HYPERGUMBO_FORCE_HEAVY"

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

#: Measured peak / estimate of whole surveys, without and with type checkers.
_MEASURED: "dict[bool, tuple[float, ...]]" = {
    False: (
        0.42, 0.44, 0.55, 0.60, 0.63, 0.68, 0.69, 0.77, 0.78, 0.78, 0.79, 0.79, 0.80, 0.81, 0.81,
        0.82, 0.82, 0.82, 0.83, 0.83, 0.84, 0.84, 0.85, 0.86, 0.86, 0.88, 0.88, 0.89, 0.89, 0.89,
        0.93, 0.94, 0.94, 0.94, 0.95, 0.96, 0.98, 0.99, 1.02,
    ),
    True: (
        0.41, 0.41, 0.58, 0.61, 0.73, 0.82, 0.82, 0.84, 0.85, 0.86, 0.87, 0.90, 0.91, 0.92, 0.96,
        0.97, 0.98, 1.00, 1.03,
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


def _language_model_mb() -> int:
    """What the sketch's language model holds before it has read anything."""
    if importlib.util.find_spec("sentence_transformers") is None:
        return 0
    from .sketch_embeddings import EMBEDDING_MODELS, _hf_model_is_cached

    return 1750 if all(map(_hf_model_is_cached, EMBEDDING_MODELS)) else 1000


def estimate_mb(
    source_mb: "dict[str, float]", checked_mb: float, *, language_model: bool,
) -> "tuple[float, float]":
    """The estimate without type checkers, and with them on ``checked_mb`` of source."""
    total = sum(source_mb.values())
    plain = 150 + 70 * total
    model = _language_model_mb() if language_model else 0
    if model:
        plain = max(plain, model + 35 * total)
    return plain, max(plain, 1000 + 260 * checked_mb) if checked_mb else plain


def forecast(
    files: Iterable[Path], backends: Collection[str], *,
    language_model: bool = True, max_files: Optional[int] = None,
) -> Optional[Forecast]:
    """What a run over ``files`` with these type checkers needs; None when the
    free memory is not known. ``max_files`` bounds the analyzers, not the
    checkers."""
    available = memory_headroom.available_memory_mb()
    if available is None:
        return None
    files = list(files)
    whole = _source_mb(files, None)
    by_checker = {
        name: sum(whole.get(language, 0.0) for language in _CHECKED[name])
        for name in sorted(backends)
    }
    checkers = tuple(name for name, size in by_checker.items() if size)
    source = whole if max_files is None else _source_mb(files, max_files)
    plain, needed = estimate_mb(source, sum(by_checker.values()), language_model=language_model)
    room = max(0, available - max(0, memory_headroom.MIN_AVAILABLE_MB))
    return Forecast(
        estimate_mb=round(needed), room_mb=room,
        chance=chance_of_running_out(needed, room, checkers=bool(checkers)),
        checkers=checkers, without_checkers_mb=round(plain))


def refuse_if_too_heavy(
    repo_root: Path, files: Iterable[Path], *,
    language_model: bool = True, max_files: Optional[int] = None,
) -> None:
    """Raise :class:`RunWouldNotFitError` when the run would probably run out
    of memory, unless the user said to run it anyway."""
    from .backend_selection import TRUTHY_VALUES, resolved_backend_set

    if os.environ.get(FORCE_ENV_VAR, "").strip().lower() in TRUTHY_VALUES:
        return
    seen = forecast(
        files, resolved_backend_set(repo_root=repo_root),
        language_model=language_model, max_files=max_files)
    if seen is not None and seen.chance >= REFUSE_AT:
        raise RunWouldNotFitError(seen)
