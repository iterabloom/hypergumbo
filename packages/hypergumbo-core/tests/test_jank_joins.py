# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.joins`` and ``hypergumbo jank``: survey columns beside churn.

The behavior maps here are written by hand, so every expected count follows
from the fixture: which functions exist, who calls them, which tests reach
them.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from hypergumbo_core.cli import main
from hypergumbo_core.jank import joins, report
from hypergumbo_core.jank.report import Options
from hypergumbo_core.schema import SCHEMA_VERSION

TANGLED = """def tangled(a, b, c):
    if a:
        for x in b:
            while c:
                if x and c or a:
                    try:
                        c -= 1
                    except ValueError:
                        pass
    return a


def simple(v):
    return v
"""


def _t(month: int) -> int:
    return int(datetime(2026, month, 1, tzinfo=timezone.utc).timestamp())


def _node(path: str, name: str, start: int, end: int, cc: int = 1) -> dict:
    return {
        "id": f"python:{path}:{start}-{end}:{name}:function", "name": name, "kind": "function",
        "path": path, "span": {"start_line": start, "end_line": end},
        "cyclomatic_complexity": cc, "meta": {"parameters": ["a"]},
    }


def _repo_and_map(repo) -> dict:
    repo.write("app/__init__.py", "")
    repo.write("app/core.py", TANGLED)
    repo.lines("app/other.py", 3)
    repo.commit(at=_t(1))
    repo.write("app/core.py", TANGLED + "\n\ndef extra():\n    return 1\n")
    repo.lines("app/other.py", 4)
    repo.lines("notes.txt", 2)
    repo.commit(at=_t(2))
    tangled = _node("app/core.py", "tangled", 1, 11, cc=7)
    simple = _node("app/core.py", "simple", 14, 15)
    helper = _node("app/other.py", "helper", 1, 2)
    test = _node("tests/test_core.py", "test_tangled", 1, 2)
    return {
        "schema_version": SCHEMA_VERSION,
        "nodes": [tangled, simple, helper, test],
        "edges": [
            {"src": test["id"], "dst": tangled["id"], "type": "calls"},
            {"src": helper["id"], "dst": tangled["id"], "type": "calls"},
            {"src": simple["id"], "dst": tangled["id"], "type": "calls"},  # same file
            {"src": helper["id"], "dst": "elsewhere", "type": "calls"},
            {"src": helper["id"], "dst": simple["id"], "type": "imports"},
        ],
    }


def test_each_file_gets_its_own_columns_never_a_blend(git_repo, tmp_path) -> None:
    behavior_map = _repo_and_map(git_repo)
    payload = report.build(git_repo.root, Options())
    joins.join(payload, behavior_map, tmp_path / "survey.json", git_repo.root)
    files = {f["path"]: f for f in payload["files"]}
    core = files["app/core.py"]["join"]
    # Two non-test functions; tangled reached by the test, simple by none;
    # one call from another non-test file (helper): the same-file call and
    # the test's call are not callers.
    assert {k: core[k] for k in ("functions", "max_cyclomatic", "callers", "untested")} == {
        "functions": 2, "max_cyclomatic": 7, "callers": 1, "untested": 1}
    worst = core["band"]["worst"]
    assert worst["name"] == "tangled" and worst["band"] == "split"
    # cognitive: if 1, for 2, while 3, if 4, two boolean runs 2, except 5.
    # mccabe is the survey's 7, under the threshold of 10.
    assert worst["flags"] == ["cognitive 17>15", "nesting 5>4"]
    assert core["band"]["counts"] == {"ok": 2, "watch": 0, "split": 1}
    assert core["summary"] == (
        "2 functions; max cyclomatic 7; 1 callers; 1 untested; "
        "band split: tangled cognitive 17>15, nesting 5>4")
    other = files["app/other.py"]["join"]
    assert other["band"]["worst"] is None and other["summary"].endswith("band ok")
    assert "join" not in files["notes.txt"]  # the survey knows nothing of it
    assert payload["joins"] == {"survey": str(tmp_path / "survey.json"), "missing": []}
    assert "band" not in payload["cells"][0]  # cells stay churn only


def test_the_band_is_computed_only_for_ranked_python_files(git_repo, tmp_path) -> None:
    behavior_map = _repo_and_map(git_repo)
    behavior_map["nodes"].append(_node("notes.txt", "weird", 1, 1))
    payload = report.build(git_repo.root, Options())
    joins.join(payload, behavior_map, tmp_path / "s.json", git_repo.root, band_files=1)
    files = {f["path"]: f for f in payload["files"]}
    assert files["app/core.py"]["join"]["band"] is not None  # most recent churn
    assert files["app/other.py"]["join"]["band"] is None  # not ranked
    assert files["notes.txt"]["join"]["max_cyclomatic"] == 1
    assert "band" not in files["notes.txt"]["join"]["summary"]
    assert joins.band_rank(files["notes.txt"]) == 3
    assert joins.band_rank({"join": {"band": {"counts": {"split": 1}}}}) == 0
    assert joins.band_rank({"join": {"band": {"counts": {"ok": 4}}}}) == 2


def test_a_ranked_file_that_is_not_python_has_no_band(git_repo, tmp_path) -> None:
    behavior_map = _repo_and_map(git_repo)
    git_repo.lines("notes.txt", 2, tag="y")  # both lines rewritten: churn
    git_repo.commit(at=_t(3))
    behavior_map["nodes"].append(_node("notes.txt", "weird", 1, 1))
    payload = report.build(git_repo.root, Options())
    joins.join(payload, behavior_map, tmp_path / "s.json", git_repo.root)
    files = {f["path"]: f for f in payload["files"]}
    assert files["notes.txt"]["recent_churn"] > 0  # ranked, as app/core.py is
    assert files["app/core.py"]["join"]["band"] is not None
    assert files["notes.txt"]["join"]["band"] is None
    assert joins.band_rank(files["notes.txt"]) == 3


def test_the_joined_table_orders_by_band_then_churn(git_repo, tmp_path) -> None:
    behavior_map = _repo_and_map(git_repo)
    git_repo.lines("app/other.py", 40)  # more recent churn than core.py
    git_repo.commit(at=_t(3))
    payload = report.build(git_repo.root, Options())
    joins.join(payload, behavior_map, tmp_path / "s.json", git_repo.root)
    text = report.text_table(payload)
    assert "churn only" not in text
    assert "ordered by readability band (split, watch, ok, none), then churn" in text
    rows = [line for line in text.splitlines() if line.startswith("  app/")]
    assert [r.split()[0] for r in rows] == ["app/core.py", "app/other.py"]
    assert "band split: tangled cognitive 17>15, nesting 5>4" in rows[0]


def test_the_command_prints_writes_and_joins(git_repo, tmp_path, capsys) -> None:
    behavior_map = _repo_and_map(git_repo)
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps(behavior_map))
    out = tmp_path / "jank.json"
    assert main(["jank", str(git_repo.root), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert text.startswith("jank: 2 commits (first-parent), by quarter;")
    assert "churn only: run `hypergumbo survey`" in text
    written = json.loads(out.read_text())
    assert (written["view"], written["schema_version"]) == ("jank", report.JANK_SCHEMA_VERSION)
    assert main(["jank", str(git_repo.root), "--input", str(survey), "--format", "json",
                 "--period", "month", "--exclude", "notes.*", "--include-mechanical"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["joins"]["missing"] == [] and document["period"]["kind"] == "month"
    assert document["excluded"] == {"pattern": 2}


def test_the_command_finds_a_cached_survey(git_repo, tmp_path, capsys, monkeypatch) -> None:
    import hypergumbo_core.cli as cli

    survey = tmp_path / "cached.json"
    survey.write_text(json.dumps(_repo_and_map(git_repo)))
    monkeypatch.setattr(cli, "_discover_input_file", lambda root: survey)
    assert main(["jank", str(git_repo.root)]) == 0
    assert "churn only" not in capsys.readouterr().out


def test_the_command_refuses_what_is_not_a_history(tmp_path: Path, capsys) -> None:
    assert main(["jank", str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("hypergumbo jank: ")
