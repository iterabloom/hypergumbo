# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cut a history's time into periods: quarters, months or releases (ADR-0065 §8).

Every period is a half-open interval ``[start, end)`` of Unix seconds, in
UTC, and the periods of one kind tile the whole history with no gap: a
quarter with no commits is still a column, because an empty column is
information (nothing happened) where a missing one is a hole. A commit
belongs to the period its committer time falls in (:func:`assign`).

QUARTER is the default. ``fiscal_start_month`` moves the year's start: with
a start month other than January, quarters are labelled ``FY<year>-Q<n>``,
the fiscal year named by the calendar year it ends in, which is the most
common convention. MONTH is ``YYYY-MM``.

RELEASE runs from one tag to the next. A tag closes the period that ends
with its commit, so the period carries the tag's name (the work that went
into that release); the work after the last tag is ``unreleased``. Tags come
from :func:`hypergumbo_core.jank.history.read_tags` (reachable from HEAD,
filtered by a pattern). A tag whose commit is not on the first-parent line
(it marks a commit on a merged branch) still bounds a period by its commit
time, and that period is marked ``approximate``. Tags on one commit share
one period and one label. Week and 4-4-5 calendars are not offered.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Sequence

PERIOD_CHOICES = ("quarter", "month", "release")


@dataclass(frozen=True)
class Period:
    """One column: ``[start, end)`` in Unix seconds, UTC."""

    label: str
    start: int
    end: int
    approximate: bool = False


@dataclass(frozen=True)
class Tag:
    """A release tag: its name, its commit's time, and whether that commit is on the line."""

    name: str
    time: int
    on_line: bool


def _utc(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _stamp(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp())


def _add_months(year: int, month: int, months: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + months
    return total // 12, total % 12 + 1


def _quarter_label(year: int, month: int, fiscal_start_month: int) -> str:
    offset = (month - fiscal_start_month) % 12
    quarter = offset // 3 + 1
    if fiscal_start_month == 1:
        return f"{year}-Q{quarter}"
    fiscal_start_year = year if month >= fiscal_start_month else year - 1
    return f"FY{fiscal_start_year + 1}-Q{quarter}"


def quarters(first: int, last: int, fiscal_start_month: int = 1) -> list[Period]:
    """The quarters from the one holding ``first`` to the one holding ``last``."""
    if not 1 <= fiscal_start_month <= 12:
        raise ValueError(f"fiscal start month must be 1-12, not {fiscal_start_month}")
    begin = _utc(first)
    offset = (begin.month - fiscal_start_month) % 12
    year, month = _add_months(begin.year, begin.month, -(offset % 3))
    return _tile(first, last, year, month, 3,
                 lambda y, m: _quarter_label(y, m, fiscal_start_month))


def months(first: int, last: int) -> list[Period]:
    """The calendar months from the one holding ``first`` to the one holding ``last``."""
    begin = _utc(first)
    return _tile(first, last, begin.year, begin.month, 1, lambda y, m: f"{y}-{m:02d}")


def _tile(first: int, last: int, year: int, month: int, step: int,
          label: Callable[[int, int], str]) -> list[Period]:
    del first  # the start month already holds it
    out: list[Period] = []
    while True:
        start = _stamp(year, month)
        if start > last:
            return out
        next_year, next_month = _add_months(year, month, step)
        out.append(Period(label(year, month), start, _stamp(next_year, next_month)))
        year, month = next_year, next_month


def releases(tags: Sequence[Tag], first: int, last: int) -> list[Period]:
    """Periods closed by each tag, oldest first, then ``unreleased`` if work follows the last."""
    by_time: dict[int, list[Tag]] = {}
    for tag in tags:
        if first <= tag.time <= last:
            by_time.setdefault(tag.time, []).append(tag)
    out: list[Period] = []
    start = first
    for time in sorted(by_time):
        group = sorted(by_time[time], key=lambda t: t.name)
        out.append(Period(
            label=", ".join(t.name for t in group), start=start, end=time + 1,
            approximate=not any(t.on_line for t in group),
        ))
        start = time + 1
    if start <= last:
        out.append(Period("unreleased", start, last + 1))
    return out


def assign(periods: Sequence[Period], times: Sequence[int]) -> list[int]:
    """The index of the period holding each time; every time must fall inside the periods."""
    starts = [p.start for p in periods]
    out = []
    for time in times:
        position = bisect.bisect_right(starts, time) - 1
        if position < 0 or time >= periods[position].end:
            raise ValueError(f"time {time} falls outside the periods")
        out.append(position)
    return out
