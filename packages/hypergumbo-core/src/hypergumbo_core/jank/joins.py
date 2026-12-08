# SPDX-License-Identifier: AGPL-3.0-or-later
"""Join a survey's columns to the ``jank`` file rows, beside churn and never blended (ADR-0065 §7).

Given a behavior map (``survey.json``) for the repository, each file row
still present at HEAD in which the survey found a non-test function or
method gains a ``join`` record (any other row gains none):

* ``functions``: the non-test functions and methods the survey found there;
* ``max_cyclomatic``: the highest ``cyclomatic_complexity`` among them
  (every language);
* ``callers``: ``calls`` edges into them from non-test symbols in OTHER
  files, the in-degree a change there has to answer to (calls from tests
  are what ``untested`` reads, so they are not counted twice);
* ``untested``: how many of them no test reaches over the call graph
  (:mod:`hypergumbo_core.reach_by_tests`, the rule ``test-coverage`` uses);
* for Python files among the rows ranked for display, ``band``: the
  readability panel's band counts (:mod:`hypergumbo_core.readability`) and
  the ``worst`` function's flags. The panel runs on the file at HEAD with
  the survey's symbols for ``mccabe``, and without the dataflow measure,
  which carries no threshold by default and so cannot change a band.

There is NO combined score, after ``score-readability``'s own argument: a
blend hides which measure fired. The text table orders the ranked rows by
band (``split``, ``watch``, ``ok``, then no band) and then by recent churn.

A survey older than HEAD joins what it knows: a file it never saw gets no
``join`` record at all, and the JSON names the survey it read
(``joins.survey``) so a reader can tell.
"""
from __future__ import annotations

import types
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Optional

from .. import readability
from ..reach_by_tests import tests_reaching

BAND_ORDER = {"split": 0, "watch": 1, "ok": 2}
_NO_BAND = 3


def _by_file(behavior_map: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])
    test_ids, targets, reached = tests_reaching(nodes, edges)
    path_of = {n["id"]: n.get("path", "") for n in nodes}
    out: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"functions": 0, "max_cyclomatic": None, "callers": 0, "untested": 0})
    for target_id, node in targets.items():
        row = out[node.get("path", "")]
        row["functions"] += 1
        cc = node.get("cyclomatic_complexity")
        if isinstance(cc, int) and (row["max_cyclomatic"] is None or cc > row["max_cyclomatic"]):
            row["max_cyclomatic"] = cc
        if not reached.get(target_id):
            row["untested"] += 1
    for edge in edges:
        if edge.get("type") != "calls":
            continue
        src, dst = edge.get("src", ""), edge.get("dst", "")
        if dst in targets and src not in test_ids and path_of.get(src) != path_of[dst]:
            out[path_of[dst]]["callers"] += 1
    return dict(out)


def _symbols_for(behavior_map: Mapping[str, Any], rel: str) -> dict[int, Any]:
    """The survey's function symbols in one file, by start line, as the panel reads them."""
    found: dict[int, Any] = {}
    for node in behavior_map.get("nodes", []):
        span = node.get("span") or {}
        if node.get("path") == rel and node.get("kind") in ("function", "method") and span:
            found[span["start_line"]] = types.SimpleNamespace(
                id=node["id"], cyclomatic_complexity=node.get("cyclomatic_complexity"),
                meta=node.get("meta") or {},
            )
    return found


def _band(repo: Path, rel: str, behavior_map: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    path = repo / rel
    if not rel.endswith(".py") or not path.is_file():
        return None
    report = readability.score_file(
        path, readability.Thresholds(), dataflow=False,
        symbols_for=lambda _p: _symbols_for(behavior_map, rel),
    )
    flagged = [s for s in report.functions if s.flags]
    worst = max(flagged, key=lambda s: (len(s.flags), s.cognitive, s.loc), default=None)
    return {
        "counts": report.summary["bands"],
        "worst": None if worst is None else {
            "name": worst.name, "band": worst.band, "flags": worst.flags,
        },
    }


def band_rank(row: Mapping[str, Any]) -> int:
    """0 for a file whose worst function is ``split``, 1 ``watch``, 2 ``ok``, 3 no band."""
    band = (row.get("join") or {}).get("band")
    if band is None:
        return _NO_BAND
    counts = band["counts"]
    for name in ("split", "watch"):
        if counts.get(name):
            return BAND_ORDER[name]
    return BAND_ORDER["ok"]


def _summary(join: Mapping[str, Any]) -> str:
    parts = [f"{join['functions']} functions"]
    if join["max_cyclomatic"] is not None:
        parts.append(f"max cyclomatic {join['max_cyclomatic']}")
    parts.append(f"{join['callers']} callers")
    parts.append(f"{join['untested']} untested")
    band = join.get("band")
    if band is not None and band["worst"] is not None:
        worst = band["worst"]
        parts.append(f"band {worst['band']}: {worst['name']} {', '.join(worst['flags'])}")
    elif band is not None:
        parts.append("band ok")
    return "; ".join(parts)


def join(payload: dict[str, Any], behavior_map: Mapping[str, Any], survey: Path,
         repo: Path, *, band_files: int = 15) -> None:
    """Add the survey's columns to ``payload``'s file rows, in place.

    The readability band is computed for the ``band_files`` files at HEAD
    with the most recent churn: the rows the text table ranks.
    """
    by_file = _by_file(behavior_map)
    ranked = sorted((f for f in payload["files"] if f["at_head"] and f["recent_churn"]),
                    key=lambda f: (-f["recent_churn"], f["path"]))[:band_files]
    banded = {f["path"] for f in ranked}
    for row in payload["files"]:
        if not row["at_head"] or row["path"] not in by_file:
            continue
        record = dict(by_file[row["path"]])
        record["band"] = _band(repo, row["path"], behavior_map) if row["path"] in banded else None
        record["summary"] = _summary(record)
        row["join"] = record
    payload["joins"] = {"survey": str(survey), "missing": []}
