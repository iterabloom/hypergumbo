# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.periods``: quarters, months and releases tile the history."""
from __future__ import annotations

import itertools
from datetime import datetime, timezone

import pytest

from hypergumbo_core.jank import history, periods
from hypergumbo_core.jank.periods import Period, Tag


def _t(year: int, month: int, day: int = 1, hour: int = 0) -> int:
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp())


def _tiles(columns: list[Period], first: int, last: int) -> None:
    """No gap, no overlap, and the history inside."""
    assert columns[0].start <= first and last < columns[-1].end
    for a, b in itertools.pairwise(columns):
        assert a.end == b.start


def test_calendar_quarters_include_empty_ones() -> None:
    first, last = _t(2025, 12, 2, 15), _t(2026, 7, 4)
    columns = periods.quarters(first, last)
    _tiles(columns, first, last)
    assert [c.label for c in columns] == ["2025-Q4", "2026-Q1", "2026-Q2", "2026-Q3"]
    assert columns[0].start == _t(2025, 10) and columns[-1].end == _t(2026, 10)


def test_a_fiscal_year_names_the_year_it_ends_in() -> None:
    first, last = _t(2025, 6, 30), _t(2026, 1, 15)
    columns = periods.quarters(first, last, fiscal_start_month=7)
    _tiles(columns, first, last)
    assert [c.label for c in columns] == ["FY2025-Q4", "FY2026-Q1", "FY2026-Q2", "FY2026-Q3"]
    assert columns[1].start == _t(2025, 7)
    with pytest.raises(ValueError, match="1-12"):
        periods.quarters(first, last, fiscal_start_month=13)


def test_months() -> None:
    first, last = _t(2025, 11, 20), _t(2026, 1, 3)
    columns = periods.months(first, last)
    _tiles(columns, first, last)
    assert [c.label for c in columns] == ["2025-11", "2025-12", "2026-01"]


def test_releases_close_at_their_tag_and_mark_off_line_tags_approximate() -> None:
    first, last = 100, 1000
    tags = [Tag("v2", 600, False), Tag("v1", 300, True), Tag("v1-final", 300, True),
            Tag("future", 2000, True)]
    columns = periods.releases(tags, first, last)
    _tiles(columns, first, last)
    assert [(c.label, c.start, c.end, c.approximate) for c in columns] == [
        ("v1, v1-final", 100, 301, False),
        ("v2", 301, 601, True),
        ("unreleased", 601, 1001, False),
    ]
    # A tag on the last commit leaves nothing unreleased.
    assert [c.label for c in periods.releases([Tag("v9", 1000, True)], first, last)] == ["v9"]
    assert [c.label for c in periods.releases([], first, last)] == ["unreleased"]


def test_assign_puts_each_time_in_its_period() -> None:
    columns = [Period("a", 0, 10), Period("b", 10, 20)]
    assert periods.assign(columns, [0, 9, 10, 19]) == [0, 0, 1, 1]
    for outside in (-1, 20):
        with pytest.raises(ValueError, match="outside"):
            periods.assign(columns, [outside])


def test_tags_are_read_from_the_repository(git_repo) -> None:
    git_repo.lines("a.py", 1)
    first = git_repo.commit(at=_t(2026, 1, 1))
    git_repo.git("tag", "v1.0")
    git_repo.git("checkout", "-q", "-b", "side")
    git_repo.lines("b.py", 1)
    git_repo.commit(at=_t(2026, 2, 1))
    git_repo.git("tag", "-a", "-m", "annotated", "v1.1-side", time=_t(2026, 2, 2))
    git_repo.git("checkout", "-q", "main")
    git_repo.git("merge", "-q", "--no-ff", "-m", "merge", "side", time=_t(2026, 3, 1))
    git_repo.git("tag", "other")
    line = {c.sha for c in history.read_history(git_repo.root)}
    tags = sorted(history.read_tags(git_repo.root, "v*", line))
    # The annotated tag's time is its commit's, not the tag object's.
    assert tags == [("v1.0", _t(2026, 1, 1), True), ("v1.1-side", _t(2026, 2, 1), False)]
    assert first in line
