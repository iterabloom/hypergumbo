# SPDX-License-Identifier: AGPL-3.0-or-later
"""The order a self-selected test run hands its files to pytest in.

WHY AN ORDER MATTERS. ``smart-test`` stops a red self-selected run fifteen
seconds after its first failure, so the wait for a red verdict is the wait
for the first failure, and every failure that comes later than fifteen
seconds after it is found only by the next run. An order cannot remove a
test; it decides how long a red run is waited for and how much of what is
broken one run shows.

THE RULE: THE CHEAPEST FIRST, AND A FILE A RULE NAMES COUNTS AS CHEAPER.
Each file has a cost, the seconds its tests took in their recent runs. A file
that some rule expects to fail on this change (it is a changed test, it ran a
changed block, it cites a changed file, it is recorded reading one as data)
has its cost divided by :data:`BOOST`. The run is sorted by that number. This
is the ordering that minimises the expected wait for a first failure when a
named file is taken to be ``BOOST`` times as likely to fail as another: by
seconds per expected failure.

WHY NOT "THE NAMED FILES FIRST". That was the order before, in blocks. Its
blocks can be half the run (a change to a script that eighty tests cite) and
hold the slowest tests of the suite; a gate that takes fifteen seconds then
waits behind tests that take two minutes each. Replayed over the red
self-selected runs on record, each order built only from earlier runs, the
median share of a run's test time spent before its first failure was 67% for
the named files in blocks by name, 19% for the whole run cheapest first with
no rule at all, and 8% for this rule; before the last failure the stop might
still have seen, 72%, 24% and 19%. Boosts of 3, 10 and 30 gave 10%, 8% and
9%: the rule is not sensitive to the number, and 10 is not tuned further.
(The replay used today's timings for past runs, and a stopped run's failure
list may be cut short; its script and output are in the lab notebook.)

WHAT WAS MEASURED AND NOT BUILT. Ordering by how often a file failed before
did not carry from one branch to another (the failures of a change are its
own), and "failed last time on this branch" did not move the runs the stop
applies to.

A FILE WITH NO KNOWN COST (new, or never timed) counts as the median known
file of the run: neither first nor last on no evidence. Ties keep the order
the files came in, so the result is a function of its inputs.
"""
from __future__ import annotations

import statistics
from typing import Collection, Iterable, Mapping

#: How many times cheaper a file counts when a rule names it.
BOOST = 10.0

#: How many of a test's recent timings its cost is the median of.
RECENT = 5


def file_seconds(timings: Mapping[str, object]) -> dict[str, float]:
    """Seconds per test file from the test-timing store's content
    (``scripts/test-leaderboard``: node id -> ``{"runs": [{"seconds": s}, …]}``,
    oldest first): each test's median over its last :data:`RECENT` runs,
    summed by file. An entry that is not of that shape, or whose key names no
    ``.py`` file, is left out; nothing here raises on a store written by
    another version."""
    seconds: dict[str, float] = {}
    for key, entry in timings.items():
        name = str(key).split("::", 1)[0]
        runs = entry.get("runs") if isinstance(entry, dict) else None
        if not name.endswith(".py") or not isinstance(runs, list):
            continue
        recent = [float(run["seconds"]) for run in runs[-RECENT:]
                  if isinstance(run, dict) and _is_number(run.get("seconds"))]
        if recent:
            seconds[name] = seconds.get(name, 0.0) + statistics.median(recent)
    return seconds


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def ordered(
    files: Iterable[str], seconds: Mapping[str, float], named: Collection[str],
    boost: float = BOOST,
) -> list[str]:
    """``files`` (each once, at its first place) by cost, cheapest first,
    where a file in ``named`` costs ``1/boost`` of its seconds and a file
    ``seconds`` does not hold costs the median of those it does. The same
    files come out as went in."""
    unique = list(dict.fromkeys(files))
    known = [seconds[name] for name in unique if name in seconds]
    typical = statistics.median(known) if known else 0.0

    def cost(name: str) -> float:
        return seconds.get(name, typical) / (boost if name in named else 1.0)

    return sorted(unique, key=cost)
