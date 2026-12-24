# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the ``jank`` report: cells per package row and period, file totals, the text table.

INPUTS are the history (:mod:`.history`), its replay (:mod:`.space`), the
periods (:mod:`.periods`) and the flags (:mod:`.mechanical`). The output is
the ``jank.json`` payload (ADR-0065 §6) without its envelope: the CLI wraps
it, because the envelope helper lives in ``commands.output`` and this package
must not import it.

A CELL is one package row in one period: ``churn``, ``new_code``,
``deleted_file`` and ``commits_touching_existing`` (commits with any churn
there), the row's ``size`` in the period (the mean of its size at the
period's start and end), and ``churn_per_kloc`` = churn per 1,000 lines of
that size. Below :data:`SIZE_FLOOR` lines the ratio is ``None`` and
``below_size_floor`` is set, so a tiny package with a few changed lines does
not top the table; the raw counts are always there. Cells with no lines at
all are left out.

SIZES AT BOUNDARIES follow the line's order: the size at a period's start is
the size after the last commit, in first-parent order, whose committer time
(running maximum) is before the start. A commit whose committer time is
earlier than its parent's (a rebase can do that) is counted in its own
period but sized at its place in the line.

WHAT IS LEFT OUT of every cell and file total, and reported instead: binary
files (no lines), generated and vendored paths and those matching the
user's ``--exclude`` patterns (``excluded``, lines per reason), and
mechanical commits unless ``include_mechanical`` (``mechanical``, listed one
by one with their reason).

FILE ROWS are keyed by the file's path at HEAD, following renames back
through history; a file deleted before HEAD keeps its last path and
``at_head: false`` (two deleted files that shared a path share a row).
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import history, mechanical, periods, space
from .history import Commit, HistoryError
from ..terminal_text import visible
from .joins import band_rank
from .periods import Period, Tag

SIZE_FLOOR = 200
RECENT_PERIODS = 4
JANK_SCHEMA_VERSION = "0.1.0"
VIEW = "jank"


@dataclass
class Options:
    """What to read and how to cut it."""

    period: str = "quarter"
    fiscal_start_month: int = 1
    tag_pattern: str = "*"
    include_mechanical: bool = False
    depth: int = space.DEFAULT_DEPTH
    recent: int = RECENT_PERIODS
    exclude: tuple[str, ...] = ()


@dataclass
class _Tally:
    churn: int = 0
    new_code: int = 0
    deleted_file: int = 0
    commits: set[int] = field(default_factory=set)
    recent_churn: int = 0
    recent_new_code: int = 0


def _periods(commits: list[Commit], repo: Path, options: Options) -> list[Period]:
    first = min(c.time for c in commits)
    last = max(c.time for c in commits)
    if options.period == "quarter":
        return periods.quarters(first, last, options.fiscal_start_month)
    if options.period == "month":
        return periods.months(first, last)
    if options.period == "release":
        line = {c.sha for c in commits}
        tags = [Tag(n, t, on) for n, t, on in history.read_tags(repo, options.tag_pattern, line)]
        return periods.releases(tags, first, last)
    raise ValueError(f"unknown period {options.period!r}; choose from {periods.PERIOD_CHOICES}")


def _boundaries(commits: list[Commit], columns: list[Period]) -> list[tuple[int, int]]:
    """``(index after which the period starts, index after which it ends)`` per period."""
    running: list[int] = []
    high = 0
    for commit in commits:
        high = max(high, commit.time)
        running.append(high)
    return [
        (bisect.bisect_left(running, p.start) - 1, bisect.bisect_left(running, p.end) - 1)
        for p in columns
    ]


def _file_names(commits: list[Commit], at_head: set[str]) -> list[list[tuple[str, bool]]]:
    """For each commit and file: ``(path at HEAD or last path, still at HEAD)``."""
    future: dict[str, tuple[str, bool]] = {p: (p, True) for p in at_head}
    names: list[list[tuple[str, bool]]] = [[] for _ in commits]
    for index in range(len(commits) - 1, -1, -1):
        commit = commits[index]
        row: list[tuple[str, bool]] = []
        for change in commit.files:
            if change.status == "D":
                name = (change.path, False)
                future.pop(change.path, None)
            else:
                name = future.get(change.path, (change.path, False))
                if change.status in ("A", "R"):
                    future.pop(change.path, None)
                if change.status == "R" and change.old_path is not None:
                    future[change.old_path] = name
            row.append(name)
        names[index] = row
    return names


def _row_sizes(snapshot: dict[str, int], rows: space.Rows, index: int) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for key, size in snapshot.items():
        out[rows.row(key, index)] += size
    return out


def _ratio(churn: int, size: float) -> Optional[float]:
    return None if size < SIZE_FLOOR else round(churn * 1000 / size, 2)


def build(repo: Path, options: Options) -> dict[str, Any]:
    """Read ``repo``'s history and build the ``jank.json`` payload (no envelope)."""
    commits = history.read_history(repo)
    if not commits:
        raise HistoryError("the repository has no commits on HEAD's first-parent line")
    columns = _periods(commits, repo, options)
    column_of = periods.assign(columns, [c.time for c in commits])
    bounds = _boundaries(commits, columns)
    wanted = {i for pair in bounds for i in pair}
    replayed = space.replay(commits, depth=options.depth, snapshot_at=wanted)
    rows = space.Rows(replayed.edges)
    ignored = mechanical.ignore_revs(repo)
    names = _file_names(commits, set(replayed.sizes))
    recent_from = max(len(columns) - options.recent, 0)

    cells: dict[tuple[str, int], _Tally] = defaultdict(_Tally)
    files: dict[tuple[str, bool], _Tally] = defaultdict(_Tally)
    excluded: dict[str, int] = defaultdict(int)
    flagged: list[dict[str, Any]] = []
    first_period: dict[str, int] = {}
    for index, commit in enumerate(commits):
        reason = mechanical.mechanical_reason(commit, ignored)
        if reason is not None:
            flagged.append({
                "sha": commit.sha, "time": commit.time, "reason": reason,
                "files": len(commit.files), "lines": sum(f.lines for f in commit.files),
                "included": options.include_mechanical,
            })
            if not options.include_mechanical:
                continue
        column = column_of[index]
        for j, change in enumerate(commit.files):
            if change.binary:
                continue
            why = mechanical.excluded_reason(change.path, options.exclude)
            if why is not None:
                excluded[why] += change.lines
                continue
            row = rows.row(replayed.keys[index][j], index)
            first_period.setdefault(row, column)
            for tally in (cells[(row, column)], files[names[index][j]]):
                tally.churn += change.churn
                tally.new_code += change.new_code
                tally.deleted_file += change.deleted_file
                if change.churn:
                    tally.commits.add(index)
                if column >= recent_from:
                    tally.recent_churn += change.churn
                    tally.recent_new_code += change.new_code

    sizes_at = {i: _row_sizes(replayed.snapshots[i], rows, i) for i in wanted}
    cell_rows = []
    for (row, column), tally in sorted(cells.items()):
        start, end = bounds[column]
        size = (sizes_at[start].get(row, 0) + sizes_at[end].get(row, 0)) / 2
        if not (tally.churn or tally.new_code or tally.deleted_file):
            continue
        cell_rows.append({
            "package": row, "period": columns[column].label,
            "churn": tally.churn, "new_code": tally.new_code,
            "deleted_file": tally.deleted_file,
            "commits_touching_existing": len(tally.commits),
            "size": round(size, 1), "churn_per_kloc": _ratio(tally.churn, size),
            "below_size_floor": size < SIZE_FLOOR,
        })

    package_rows = _packages(rows, replayed, first_period, columns)
    file_rows = [
        {
            "path": path, "at_head": alive, "size": replayed.sizes.get(path) if alive else None,
            "churn": t.churn, "new_code": t.new_code, "deleted_file": t.deleted_file,
            "commits_touching_existing": len(t.commits),
            "recent_churn": t.recent_churn, "recent_new_code": t.recent_new_code,
        }
        for (path, alive), t in sorted(files.items(), key=lambda kv: (-kv[1].churn, kv[0]))
    ]
    return {
        "history": {
            "mode": "first-parent", "head": commits[-1].sha, "commits": len(commits),
            "first_time": commits[0].time, "last_time": commits[-1].time,
        },
        "period": {
            "kind": options.period, "fiscal_start_month": options.fiscal_start_month,
            "tag_pattern": options.tag_pattern if options.period == "release" else None,
            "recent_periods": min(options.recent, len(columns)),
        },
        "exclude_patterns": list(options.exclude),
        "joins": {"survey": None, "missing": ["complexity", "callers", "tests"]},
        "size_floor": SIZE_FLOOR,
        "periods": [
            {"label": p.label, "start": p.start, "end": p.end, "approximate": p.approximate}
            for p in columns
        ],
        "packages": package_rows,
        "cells": cell_rows,
        "files": file_rows,
        "mechanical": flagged,
        "excluded": dict(sorted(excluded.items())),
    }


def _packages(rows: space.Rows, replayed: space.Replay, first_period: dict[str, int],
              columns: list[Period]) -> list[dict[str, Any]]:
    names: dict[str, list[dict[str, Any]]] = defaultdict(list)
    lineage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in replayed.edges:
        record = {"from": edge.source, "to": edge.target, "commit": edge.commit,
                  "share": edge.share, "joined": edge.joined}
        lineage[rows.row(edge.source, edge.index)].append(record)
        target_row = rows.row(edge.target, edge.index)
        if target_row != rows.row(edge.source, edge.index):
            lineage[target_row].append(record)
        if edge.joined:
            names[target_row].append({"name": edge.source, "until_commit": edge.commit})
    return [
        {
            "key": row, "names": names.get(row, []), "lineage": lineage.get(row, []),
            "first_period": columns[column].label,
        }
        for row, column in sorted(first_period.items())
    ]


def text_table(payload: dict[str, Any], top: int = 15) -> str:
    """The agents' view: top packages per period by ratio, and top files, with raw counts beside."""
    out: list[str] = []
    hist = payload["history"]
    out.append(
        f"jank: {hist['commits']} commits ({hist['mode']}), by {payload['period']['kind']}; "
        f"churn = lines added and deleted in files that already existed"
    )
    if payload["joins"]["missing"]:
        out.append("churn only: run `hypergumbo survey` to add complexity, callers and tests")
    cells = payload["cells"]
    ranked = sorted(
        (c for c in cells if c["churn_per_kloc"] is not None),
        key=lambda c: (-c["churn_per_kloc"], c["package"], c["period"]),
    )[:top]
    out.append("")
    out.append(f"top {len(ranked)} package-periods by churn per 1,000 lines "
               f"(size floor {payload['size_floor']} lines):")
    for c in ranked:
        out.append(
            f"  {c['period']:<12} {c['package']}  {c['churn_per_kloc']:>9.1f}/kloc  "
            f"churn {c['churn']}, new {c['new_code']}, size {c['size']:.0f}, "
            f"{c['commits_touching_existing']} commits"
        )
    recent = payload["period"]["recent_periods"]
    file_rank = sorted((f for f in payload["files"] if f["at_head"] and f["recent_churn"]),
                       key=lambda f: (-f["recent_churn"], f["path"]))[:top]
    order = f"top {len(file_rank)} files by churn in the last {recent} periods"
    if not payload["joins"]["missing"]:
        file_rank.sort(key=lambda f: (band_rank(f), -f["recent_churn"], f["path"]))
        order += ", ordered by readability band (split, watch, ok, none), then churn"
    out.append("")
    out.append(order + ":")
    for f in file_rank:
        out.append(_file_line(f))
    if payload["mechanical"]:
        state = "included" if payload["mechanical"][0]["included"] else "left out"
        out.append("")
        out.append(f"{len(payload['mechanical'])} mechanical commits {state} "
                   f"(--include-mechanical changes this): "
                   + ", ".join(f"{m['sha'][:9]} {m['reason']}" for m in payload["mechanical"][:5])
                   + (" ..." if len(payload["mechanical"]) > 5 else ""))
    if payload["excluded"]:
        out.append("excluded lines: " + ", ".join(f"{k} {v}" for k, v in payload["excluded"].items()))
    # Paths, packages and release tags are the repository's text: each line
    # is one line of the table, so a newline or ESC inside one is shown, not
    # obeyed (``terminal_text``).
    return "\n".join(visible(line) for line in out)


def _file_line(f: dict[str, Any]) -> str:
    line = (f"  {f['path']}  recent churn {f['recent_churn']}, new {f['recent_new_code']}; "
            f"all-time churn {f['churn']}, {f['commits_touching_existing']} commits")
    join = f.get("join")
    if join:
        line += "; " + join["summary"]
    return line
