# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cycle log: how long a change takes to reach dev, kept append-only.

WHY THIS EXISTS. A speedup to local tests or CI can help and then fade
unnoticed. This log keeps numbers that match the experience of the cycle,
collected continuously, so that a drop is seen as a number rather than a
feeling. It collects; it does not diagnose. The report
marks a change against the recent past and says nothing about its cause.

THE LOG. ``~/hypergumbo_lab_notebook/cycle_log.jsonl`` (``HG_CYCLE_LOG``),
one JSON object per line, appended and never rewritten. Three kinds of row:

* ``"row": "merge"``, one per PR the auto-pr ledger
  (``.git/AUTOPR_HISTORY.jsonl``, INV-rahib) recorded as merged:

  - ``since_previous_merge_min``: from the previous merge to this one. The
    nearest thing in the record to how long one change takes, as one change
    follows another (the work is one thing at a time).
  - ``first_commit_to_merge_min``: from the earliest author date among the
    PR's commits to the merge. Agents commit late, so this is mostly the
    pre-PR check, CI and the merge, not the work.
  - ``autopr_to_merge_min``: from the last auto-pr run that began after the
    previous merge to this merge: the wait for CI and the merge.
  - ``ci_failed_since_previous_merge``: auto-pr runs that ended ``ci_failed``
    between the previous merge and this one.
  - ``local_runs``, ``local_tests_ran``, ``local_runs_timed``,
    ``local_test_seconds``: the local ``smart-test`` runs in the window
    since the previous merge (``run_records.jsonl``). A test that ran in
    three runs counts three times. Seconds are summed over the runs that
    stored a duration (``local_runs_timed`` of them; older run records
    store none).
  - ``lines_added``, ``lines_deleted``, ``files_changed``: the PR's diff;
    ``manifest_lines`` is the part of it in ``.ci/affected-tests.txt``,
    which every PR regenerates.
  - ``kind``: ``tracker`` when the merged commit is a ``tracker:`` commit,
    else ``feature``.

* ``"row": "run"``, one per local test run: when it ended, how its tests
  were chosen, how many ran, its exit, its seconds, its branch.

* ``"row": "item"``, when a tracker item was mentioned in the session
  transcripts after it was filed: ``cycle_mentions.py``.

THE WINDOW IS TIME, NOT THE BRANCH. A merge's local runs are the runs that
ended after the previous merge and by this one. The work is one thing at a
time (AGENTS.md), so the window is the PR's; the auto-pr ledger does not
name the PR's branch, so nothing finer is available for the history. Run
rows store their branch (``branch``), which a finer cut can use.

A PR'S COMMITS are found by walking dev's first-parent history back from the
merged commit, stopping at an earlier merged commit of the ledger, at the
manifest's ``# Baseline:``, or where the walk crosses between ``tracker:``
commits and others: a feature PR stops at a ``tracker:`` commit (tracker
syncs land between PRs and are no PR's work), and a tracker merge stops at
the first commit that is not one. A walk that finds no stop within
:data:`MAX_PR_COMMITS` has no base, and the row's git numbers are null.

UNKNOWN IS NULL, NEVER 0. The first merge in the ledger has no previous
merge and so no window. A window that began before the first run record has
no local numbers. A merged commit this clone does not have has no git
numbers. A sum or a median must skip a null; a 0 would read as a claim.

CHEAP ENOUGH TO RUN AFTER EVERY TEST RUN. ``smart-test`` calls ``collect``
at the end of each local run. The run records (tens of MB) and the log are
read from their ends (:func:`read_rows_since`); the ledger is small; git is
asked only about new merges. A lock serialises two runs that end together.

THE REPORT compares the median of each measure over the last day and the
last week with its median over the 28 days before that week, and marks a
ratio outside [1/1.5, 1.5] as ``up`` or ``down``. Tracker merges are left
out of the merge measures.
"""
from __future__ import annotations

import argparse
import bisect
import fcntl
import json
import os
import statistics
import subprocess  # nosec B404 -- git, with fixed arguments
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

_NOTEBOOK = Path.home() / "hypergumbo_lab_notebook"
#: The walk back from a merged commit gives up here (see the module docstring).
MAX_PR_COMMITS = 300
MANIFEST = ".ci/affected-tests.txt"
#: A ratio of a recent median to the baseline's outside [1/BAND, BAND] is marked.
BAND = 1.5
#: Rows end up in a log in time order give or take parallel writers; reading
#: back stops this far before the cut, so a row written a little late is kept.
_SLACK = timedelta(hours=1)

Row = dict[str, object]


# ── time ─────────────────────────────────────────────────────────────────────

def _parse(stamp: object) -> Optional[datetime]:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _row_time(row: Row) -> Optional[datetime]:
    """When a row happened, whichever log it is from: a run record or a run
    row (``at``), an auto-pr ledger row (``timestamp``), a merge row
    (``merged_at``)."""
    return _parse(row.get("at") or row.get("timestamp") or row.get("merged_at"))


def _minutes(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds() / 60, 1)


# ── reading JSONL from the end ───────────────────────────────────────────────

def _lines_backward(path: Path, block: int) -> Iterable[bytes]:
    """The file's lines, last first, read in ``block``-byte pieces."""
    with path.open("rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        carry = b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            fh.seek(pos)
            parts = (fh.read(step) + carry).split(b"\n")
            carry = parts[0]
            yield from reversed(parts[1:])
        yield carry


def _rows_backward(path: Path, block: int = 1 << 20) -> Iterable[Row]:
    """Each JSON object in ``path``, last first; a line that is not one (a
    torn last line, a blank) is skipped."""
    for line in _lines_backward(path, block):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def read_rows_since(path: Path, since: Optional[datetime], *,
                    block: int = 1 << 20) -> list[Row]:
    """The rows of ``path`` that happened after ``since`` (every row when
    ``since`` is None), in file order. Reads from the end and stops
    :data:`_SLACK` before ``since``, so a large log costs what is new in it."""
    if not path.exists():
        return []
    got: list[Row] = []
    for row in _rows_backward(path, block):
        when = _row_time(row)
        if since is None:
            got.append(row)
        elif when is not None:
            if when <= since - _SLACK:
                break
            if when > since:
                got.append(row)
    got.reverse()
    return got


def _first_time(path: Path) -> Optional[datetime]:
    """When the first row of ``path`` happened, reading from the start."""
    if path.exists():
        with path.open("rb") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                when = _row_time(row) if isinstance(row, dict) else None
                if when is not None:
                    return when
    return None


# ── git ──────────────────────────────────────────────────────────────────────

def _git(repo: Path, *argv: str) -> Optional[str]:
    done = subprocess.run(["git", "-C", str(repo), *argv],  # noqa: S603, S607  # nosec B603 B607
                          capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def _baseline(repo: Path, sha: str) -> Optional[str]:
    """The ``# Baseline:`` commit of the manifest at ``sha``, if it names one."""
    for line in (_git(repo, "show", f"{sha}:{MANIFEST}") or "").splitlines():
        if line.startswith("# Baseline:"):
            return line.split(":", 1)[1].strip() or None
    return None


def _pr_commits(repo: Path, sha: str, earlier_merges: set[str]
                ) -> tuple[Optional[str], list[str], Optional[str]]:
    """(base, the PR's author dates, kind) of the PR merged as ``sha``. The
    walk is the module docstring's; base is None when it found no stop, and
    kind is None when this clone does not have ``sha``."""
    out = _git(repo, "log", "--first-parent", f"-n{MAX_PR_COMMITS + 1}",
               "--format=%H%x1f%aI%x1f%s", sha)
    if out is None:
        return None, [], None
    baseline = _baseline(repo, sha)
    walk = [line.split("\x1f", 2) for line in out.splitlines()]
    kind = "tracker" if walk[0][2].startswith("tracker:") else "feature"
    authored: list[str] = []
    for commit, author_date, subject in walk:
        crossed = subject.startswith("tracker:") != (kind == "tracker")
        if authored and (commit in earlier_merges or commit == baseline or crossed):
            return commit, authored, kind
        authored.append(author_date)
    return None, [], kind


def _diff(repo: Path, base: str, sha: str) -> tuple[int, int, int, int]:
    """(lines added, lines deleted, files, lines in the manifest) of
    ``base..sha``. A binary file counts as a file with no lines."""
    added = deleted = files = manifest = 0
    for line in (_git(repo, "diff", "--numstat", base, sha) or "").splitlines():
        plus, minus, path = line.split("\t", 2)
        a = int(plus) if plus.isdigit() else 0
        d = int(minus) if minus.isdigit() else 0
        added, deleted, files = added + a, deleted + d, files + 1
        if path == MANIFEST:
            manifest += a + d
    return added, deleted, files, manifest


# ── collecting ───────────────────────────────────────────────────────────────

class _Timeline:
    """Rows sorted by time, with the rows in a half-open window found by
    bisection (a backfill asks once per merge)."""

    def __init__(self, rows: Iterable[Row]) -> None:
        timed = sorted(((w, r) for r in rows if (w := _row_time(r)) is not None),
                       key=lambda pair: pair[0])
        self.times = [w for w, _ in timed]
        self.rows = [r for _, r in timed]

    def between(self, start: Optional[datetime], end: datetime, *,
                include_end: bool) -> list[Row]:
        """The rows after ``start`` (from the first when None) and before
        ``end``, or at it when ``include_end``."""
        lo = 0 if start is None else bisect.bisect_right(self.times, start)
        hi = (bisect.bisect_right if include_end else bisect.bisect_left)(self.times, end)
        return self.rows[lo:hi]


def _local(runs: _Timeline, start: Optional[datetime], end: datetime,
           first_run: Optional[datetime]) -> Row:
    """The local runs in the merge's window (module docstring), or nulls
    when the window is unknown or began before the run records did."""
    if start is None or first_run is None or start < first_run:
        return {"local_runs": None, "local_tests_ran": None, "local_runs_timed": None,
                "local_test_seconds": None}
    inside = runs.between(start, end, include_end=True)
    timed = [float(s) for r in inside if (s := _num(r.get("wall_s"))) is not None]
    return {"local_runs": len(inside),
            # A run that left no junit report has no count and adds nothing.
            "local_tests_ran": sum(int(n) for r in inside
                                   if (n := _num(r.get("tests_ran"))) is not None),
            "local_runs_timed": len(timed),
            "local_test_seconds": round(sum(timed), 1) if timed else None}


def _merge_row(repo: Path, merge: Row, merged_at: datetime, previous: Optional[datetime],
               ledger: _Timeline, runs: _Timeline, first_run: Optional[datetime],
               earlier_merges: set[str]) -> Row:
    between = ledger.between(previous, merged_at, include_end=False)
    started = [_row_time(r) for r in between if r.get("final_state") == "detached_watching"]
    sha = merge.get("merged_sha")
    base, authored, kind = (_pr_commits(repo, sha, earlier_merges)
                            if isinstance(sha, str) and sha else (None, [], None))
    git: Row = {"base": None, "commits": None, "lines_added": None, "lines_deleted": None,
                "files_changed": None, "manifest_lines": None,
                "first_commit_to_merge_min": None}
    if base is not None and isinstance(sha, str):
        added, deleted, files, manifest = _diff(repo, base, sha)
        first = min((w for a in authored if (w := _parse(a)) is not None), default=None)
        git = {"base": base, "commits": len(authored), "lines_added": added,
               "lines_deleted": deleted, "files_changed": files, "manifest_lines": manifest,
               "first_commit_to_merge_min": _minutes(first, merged_at)}
    return {
        "row": "merge", "pr": merge.get("pr_number"), "merged_at": merge.get("timestamp"),
        "merged_sha": sha, "kind": kind,
        "window_start": None if previous is None else previous.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "since_previous_merge_min": _minutes(previous, merged_at),
        "autopr_to_merge_min": _minutes(started[-1], merged_at) if started else None,
        "ci_failed_since_previous_merge": (
            None if previous is None
            else sum(1 for r in between if r.get("final_state") == "ci_failed")),
        **git,
        **_local(runs, previous, merged_at, first_run),
    }


def _run_row(record: Row) -> Row:
    return {"row": "run", "at": record.get("at"), "kind": record.get("kind"),
            "tests_ran": record.get("tests_ran"), "exit": record.get("exit"),
            "wall_s": record.get("wall_s"), "tests_s": record.get("tests_s"),
            "branch": record.get("branch")}


def _merge_key(pr: object, merged_at: object) -> object:
    return pr if pr is not None else merged_at


def _logged_tail(log: Path) -> tuple[Optional[datetime], set[object],
                                     Optional[datetime], list[str]]:
    """What the log already holds at its end: (the last merge's time, the
    merge keys at that time, the last run's time, the run rows at that
    time as JSON), read back until a row of each kind has been seen."""
    last_merge: Optional[datetime] = None
    last_run: Optional[datetime] = None
    keys: set[object] = set()
    runs_at_last: list[str] = []
    if log.exists():
        for row in _rows_backward(log):
            when = _row_time(row)
            if row.get("row") == "merge":
                last_merge = last_merge or when
                if when == last_merge:
                    keys.add(_merge_key(row.get("pr"), row.get("merged_at")))
            elif row.get("row") == "run":
                last_run = last_run or when
                if when == last_run:
                    runs_at_last.append(json.dumps(row, sort_keys=True))
            if last_merge is not None and last_run is not None:
                break
    return last_merge, keys, last_run, runs_at_last


def collect(*, repo: Path, ledger: Path, runs: Path, log: Path) -> int:
    """Append to ``log`` what is new in the ledger and the run records;
    return how many rows were appended."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{log}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        log.touch()
        last_merge, merge_keys, last_run, runs_at_last = _logged_tail(log)
        out: list[Row] = []

        history = _Timeline(read_rows_since(ledger, None))
        merges = [(w, r) for w, r in zip(history.times, history.rows, strict=True)
                  if r.get("final_state") == "merged"]
        new = {i for i, (w, r) in enumerate(merges)
               if last_merge is None or w > last_merge
               or (w == last_merge
                   and _merge_key(r.get("pr_number"), r.get("timestamp")) not in merge_keys)}
        if new:
            first = min(new)
            cut = merges[first - 1][0] if first > 0 else None
            window_runs = _Timeline(read_rows_since(runs, cut))
            first_run = _first_time(runs)
            earlier: set[str] = set()
            for i, (merged_at, merge) in enumerate(merges):
                if i in new:
                    previous = merges[i - 1][0] if i > 0 else None
                    out.append(_merge_row(repo, merge, merged_at, previous, history,
                                          window_runs, first_run, earlier))
                if merge.get("merged_sha"):
                    earlier.add(str(merge["merged_sha"]))

        # Runs: those after the last logged one, and any at its very second
        # not logged yet (two runs can end in the same second).
        since = None if last_run is None else last_run - timedelta(seconds=1)
        for record in read_rows_since(runs, since):
            row = _run_row(record)
            text = json.dumps(row, sort_keys=True)
            if text in runs_at_last:
                runs_at_last.remove(text)
            else:
                out.append(row)

        if out:
            with log.open("a") as fh:
                fh.writelines(json.dumps(r) + "\n" for r in out)
        return len(out)


# ── the report ───────────────────────────────────────────────────────────────

def _num(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _median(values: Sequence[float]) -> Optional[float]:
    return round(statistics.median(values), 1) if values else None


def _lines_changed(row: Row) -> Optional[float]:
    added, deleted, manifest = (_num(row.get(k)) for k in
                                ("lines_added", "lines_deleted", "manifest_lines"))
    if added is None or deleted is None or manifest is None:
        return None
    return added + deleted - manifest


#: (key, label, the row kind it reads, one row's value)
_MEASURES: list[tuple[str, str, str, Callable[[Row], Optional[float]]]] = [
    ("since_previous_merge_min", "previous merge -> merge (min)", "merge",
     lambda r: _num(r.get("since_previous_merge_min"))),
    ("first_commit_to_merge_min", "first commit -> merge (min)", "merge",
     lambda r: _num(r.get("first_commit_to_merge_min"))),
    ("autopr_to_merge_min", "auto-pr -> merge (min)", "merge",
     lambda r: _num(r.get("autopr_to_merge_min"))),
    ("local_tests_ran_per_merge", "local tests run per merge", "merge",
     lambda r: _num(r.get("local_tests_ran"))),
    ("local_test_seconds_per_merge", "local test seconds per merge", "merge",
     lambda r: _num(r.get("local_test_seconds"))),
    ("lines_changed_per_merge", "lines changed per merge (no manifest)", "merge",
     _lines_changed),
    ("local_run_wall_s", "one local run (s)", "run", lambda r: _num(r.get("wall_s"))),
]
_WINDOW_DAYS = {"last_24h": 1, "last_7d": 7, "baseline": 28}


def _flag(recent: Optional[float], baseline: Optional[float]) -> Optional[str]:
    if recent is None or not baseline:
        return None
    ratio = recent / baseline
    return "up" if ratio >= BAND else "down" if ratio <= 1 / BAND else None


def _flagged(values: dict[str, Optional[float]]) -> Row:
    return {**values, "flag_24h": _flag(values["last_24h"], values["baseline"]),
            "flag_7d": _flag(values["last_7d"], values["baseline"])}


def report(rows: list[Row], *, now: datetime) -> dict[str, Row]:
    """Each measure's median over the last 24 hours, the last 7 days and the
    28 days before those 7 (``baseline``), with ``up``/``down`` marks; and
    feature merges per day over the same windows."""
    windows = {"last_24h": (now - timedelta(days=1), now),
               "last_7d": (now - timedelta(days=7), now),
               "baseline": (now - timedelta(days=35), now - timedelta(days=7))}

    def inside(kind: str, name: str) -> list[Row]:
        lo, hi = windows[name]
        return [r for r in rows if r.get("row") == kind and r.get("kind") != "tracker"
                and (w := _row_time(r)) is not None and lo <= w <= hi]

    got: dict[str, Row] = {}
    for key, _label, kind, read in _MEASURES:
        got[key] = _flagged({
            name: _median([v for r in inside(kind, name) if (v := read(r)) is not None])
            for name in windows})
    got["merges_per_day"] = _flagged({
        name: len(inside("merge", name)) / _WINDOW_DAYS[name] for name in windows})
    return got


def render(got: dict[str, Row], *, now: datetime) -> str:
    labels = {"merges_per_day": "feature merges per day",
              **{key: label for key, label, _, _ in _MEASURES}}

    def cell(value: object) -> str:
        return "—" if value is None else f"{value:.1f}" if isinstance(value, float) else str(value)

    lines = [f"cycle log at {now.strftime('%Y-%m-%d %H:%MZ')}: medians; baseline = the 28 "
             f"days before the last 7; UP/DOWN = a ratio to the baseline outside "
             f"[1/{BAND}, {BAND}]",
             f"{'measure':40} {'24h':>9} {'7d':>9} {'baseline':>9}  marks"]
    for key in ["merges_per_day", *(k for k, _, _, _ in _MEASURES)]:
        g = got[key]
        marks = " ".join(f"{str(g[flag]).upper()} ({span})" for flag, span in
                         (("flag_24h", "24h"), ("flag_7d", "7d")) if g[flag])
        lines.append(f"{labels[key]:40} {cell(g['last_24h']):>9} {cell(g['last_7d']):>9} "
                     f"{cell(g['baseline']):>9}  {marks}".rstrip())
    return "\n".join(lines)


# ── the command ──────────────────────────────────────────────────────────────

def _git_dir(repo: Path) -> Path:
    found = (_git(repo, "rev-parse", "--git-common-dir") or ".git").strip()
    return (repo / found).resolve()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cycle-log", description="Collect and report the cycle log (cycle_log.py).")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--ledger", default=None,
                        help="the auto-pr ledger (default: <git dir>/AUTOPR_HISTORY.jsonl)")
    parser.add_argument("--runs", default=None, help="the run records (HG_RUN_RECORDS)")
    parser.add_argument("--log", default=None, help="the cycle log (HG_CYCLE_LOG)")
    sub = parser.add_subparsers(dest="command", required=True)
    col = sub.add_parser("collect", help="append what is new")
    col.add_argument("--quiet", action="store_true")
    rep = sub.add_parser("report", help="print the measures against their baseline")
    rep.add_argument("--json", action="store_true")
    rep.add_argument("--now", default=None, help="an ISO time to report at (default: now)")
    args = parser.parse_args(argv)

    repo = Path(args.repo_root).resolve()
    ledger = Path(args.ledger) if args.ledger else _git_dir(repo) / "AUTOPR_HISTORY.jsonl"
    runs = Path(args.runs or os.environ.get("HG_RUN_RECORDS", _NOTEBOOK / "run_records.jsonl"))
    log = Path(args.log or os.environ.get("HG_CYCLE_LOG", _NOTEBOOK / "cycle_log.jsonl"))

    if args.command == "collect":
        # Imported here: cycle_mentions imports this module.
        from hypergumbo_core.cycle_mentions import collect_mentions, items_from_tracker

        n = collect(repo=repo, ledger=ledger, runs=runs, log=log)
        m = collect_mentions(repo=repo, log=log,
                             load_items=items_from_tracker(_git_dir(repo).parent))
        if not args.quiet:
            print(f"cycle-log: {n} merge and run row(s), {m} item row(s) appended to {log}")
        return 0
    now = _parse(args.now) or datetime.now(timezone.utc)
    got = report(read_rows_since(log, now - timedelta(days=36)), now=now)
    print(json.dumps(got, indent=2) if args.json else render(got, now=now))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
