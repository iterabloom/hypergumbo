# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.report``: cells, file rows and the text table.

Properties: per-period cells add up to the history's totals; file rows add
up to the same totals; a mechanical commit is listed and left out unless
asked for; excluded lines are counted, not lost; building twice gives the
same document.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from hypergumbo_core.jank import history, mechanical, report
from hypergumbo_core.jank.history import HistoryError
from hypergumbo_core.jank.report import Options


def _t(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


def _history_repo(repo) -> None:
    """Two packages over three quarters, a rename, a deletion, a vendored path."""
    repo.write("app/__init__.py", "")
    repo.lines("app/core.py", 300, tag="c")
    repo.lines("tools/run.sh", 20, tag="r")
    repo.lines("vendor/lib/x.c", 50, tag="v")
    repo.commit(at=_t(2026, 1, 10))
    repo.write("app/core.py", "".join(f"c{i}\n" for i in range(290)) + "new1\nnew2\n")
    repo.lines("tools/run.sh", 25, tag="r")
    repo.commit(at=_t(2026, 2, 10))
    repo.move("app/core.py", "app/engine.py")
    repo.commit(at=_t(2026, 4, 10))
    repo.write("app/engine.py", "".join(f"c{i}\n" for i in range(280)) + "x\n")
    repo.lines("vendor/lib/x.c", 60, tag="v")
    repo.lines("manifest.txt", 5)
    repo.commit(at=_t(2026, 5, 1))
    repo.remove("tools/run.sh")
    repo.commit(at=_t(2026, 8, 1))


def _totals(rows, key="churn"):
    return sum(r[key] for r in rows)


def test_cells_and_file_rows_add_up_to_the_history(git_repo) -> None:
    _history_repo(git_repo)
    payload = report.build(git_repo.root, Options())
    commits = history.read_history(git_repo.root)
    counted = [f for c in commits for f in c.files
               if not f.binary and mechanical.excluded_reason(f.path) is None]
    for key in ("churn", "new_code", "deleted_file"):
        expected = sum(getattr(f, key) for f in counted)
        assert _totals(payload["cells"], key) == expected == _totals(payload["files"], key)
    assert [p["label"] for p in payload["periods"]] == ["2026-Q1", "2026-Q2", "2026-Q3"]
    # The vendored file's lines are counted apart, not lost.
    vendored = sum(f.lines for c in commits for f in c.files if f.path.startswith("vendor/"))
    assert payload["excluded"] == {"vendored": vendored}
    assert payload["history"]["mode"] == "first-parent"
    assert payload["history"]["commits"] == len(commits)
    assert payload["joins"] == {"survey": None, "missing": ["complexity", "callers", "tests"]}


def test_a_cell_carries_its_raw_counts_and_a_ratio_above_the_floor(git_repo) -> None:
    _history_repo(git_repo)
    payload = report.build(git_repo.root, Options())
    cells = {(c["package"], c["period"]): c for c in payload["cells"]}
    q1 = cells[("app", "2026-Q1")]
    # 300 lines created, then 10 deleted and 2 added in one existing file.
    assert (q1["new_code"], q1["churn"], q1["commits_touching_existing"]) == (300, 12, 1)
    # Size: 0 before the quarter, 292 after it.
    assert q1["size"] == 146.0 and q1["below_size_floor"] and q1["churn_per_kloc"] is None
    q2 = cells[("app", "2026-Q2")]
    assert q2["size"] == (292 + 281) / 2 and q2["churn_per_kloc"] == round(
        q2["churn"] * 1000 / q2["size"], 2)
    tools = cells[("tools", "2026-Q3")]
    assert tools["deleted_file"] == 25 and tools["churn"] == 0


def test_file_rows_follow_renames_to_the_path_at_head(git_repo) -> None:
    _history_repo(git_repo)
    payload = report.build(git_repo.root, Options(recent=1))
    files = {f["path"]: f for f in payload["files"]}
    engine = files["app/engine.py"]
    # core.py's history is engine.py's: created as core.py, edited, renamed, edited.
    assert engine["at_head"] and engine["size"] == 281
    # The second edit deletes 12 lines (c280-c289, new1, new2) and adds one (x).
    assert engine["new_code"] == 300 and engine["churn"] == 12 + 13
    assert "app/core.py" not in files
    gone = files["tools/run.sh"]
    assert not gone["at_head"] and gone["size"] is None and gone["deleted_file"] == 25
    # Only the last period is recent: the deletion, no churn.
    assert engine["recent_churn"] == 0 and payload["period"]["recent_periods"] == 1


def test_a_mechanical_commit_is_listed_and_left_out_unless_asked(git_repo) -> None:
    for i in range(mechanical.WIDE_FILES):
        git_repo.lines(f"pkg/f{i}.py", 10, tag="a")
    git_repo.commit(at=_t(2026, 1, 1))
    for i in range(mechanical.WIDE_FILES):
        git_repo.lines(f"pkg/f{i}.py", 10, tag="b")  # every line rewritten in place
    sha = git_repo.commit(at=_t(2026, 1, 2))
    left_out = report.build(git_repo.root, Options())
    (flag,) = left_out["mechanical"]
    assert (flag["sha"], flag["reason"], flag["included"]) == (sha, "wide-symmetric", False)
    assert _totals(left_out["cells"]) == 0
    put_back = report.build(git_repo.root, Options(include_mechanical=True))
    assert _totals(put_back["cells"]) == 20 * mechanical.WIDE_FILES
    assert put_back["mechanical"][0]["included"] is True


def test_exclude_patterns_and_month_and_release_periods(git_repo) -> None:
    _history_repo(git_repo)
    git_repo.git("tag", "v1", "HEAD~2")
    payload = report.build(git_repo.root, Options(period="month", exclude=("manifest.*",)))
    assert payload["excluded"]["pattern"] == 5
    assert payload["exclude_patterns"] == ["manifest.*"]
    assert [p["label"] for p in payload["periods"]][:2] == ["2026-01", "2026-02"]
    releases = report.build(git_repo.root, Options(period="release", tag_pattern="v*"))
    assert [p["label"] for p in releases["periods"]] == ["v1", "unreleased"]
    assert releases["period"]["tag_pattern"] == "v*"
    with pytest.raises(ValueError, match="unknown period"):
        report.build(git_repo.root, Options(period="week"))


def test_building_twice_gives_the_same_document(git_repo) -> None:
    _history_repo(git_repo)
    first = json.dumps(report.build(git_repo.root, Options()), sort_keys=True)
    assert first == json.dumps(report.build(git_repo.root, Options()), sort_keys=True)


def test_a_move_names_the_row_and_records_its_lineage(git_repo) -> None:
    git_repo.write("old/__init__.py", "")
    git_repo.lines("old/a.py", 250)
    git_repo.commit(at=_t(2026, 1, 1))
    git_repo.move("old/__init__.py", "new/__init__.py")
    git_repo.move("old/a.py", "new/a.py")
    sha = git_repo.commit(at=_t(2026, 2, 1))
    git_repo.lines("new/a.py", 240)
    git_repo.commit(at=_t(2026, 3, 1))
    payload = report.build(git_repo.root, Options())
    (row,) = payload["packages"]
    assert row["key"] == "new" and row["first_period"] == "2026-Q1"
    assert row["names"] == [{"name": "old", "until_commit": sha}]
    assert row["lineage"] == [{"from": "old", "to": "new", "commit": sha, "share": 1.0,
                               "joined": True}]


def test_a_split_is_recorded_on_both_rows_and_joins_neither(git_repo) -> None:
    git_repo.write("whole/__init__.py", "")
    for i in range(4):
        git_repo.lines(f"whole/m{i}.py", 60, tag=f"m{i}_")
    git_repo.commit(at=_t(2026, 1, 1))
    for i, side in enumerate(("left", "left", "right", "right")):
        git_repo.move(f"whole/m{i}.py", f"{side}/m{i}.py")
    git_repo.write("left/__init__.py", "")
    git_repo.write("right/__init__.py", "")
    git_repo.remove("whole/__init__.py")
    sha = git_repo.commit(at=_t(2026, 2, 1))
    payload = report.build(git_repo.root, Options())
    rows = {row["key"]: row for row in payload["packages"]}
    to_left, to_right = ({"from": "whole", "to": side, "commit": sha, "share": 0.5,
                          "joined": False} for side in ("left", "right"))
    # The source row lists both edges; each target row lists its own; no
    # row takes the other's name, since a split joins nothing.
    assert sorted(rows["whole"]["lineage"], key=lambda e: e["to"]) == [to_left, to_right]
    assert rows["left"]["lineage"] == [to_left] and rows["right"]["lineage"] == [to_right]
    assert all(row["names"] == [] for row in rows.values())


def test_a_binary_file_is_no_file_row_and_adds_no_lines(git_repo) -> None:
    git_repo.write("app/__init__.py", "")
    git_repo.lines("app/core.py", 10, tag="a")
    git_repo.write_bytes("app/blob.bin", b"\x00\x01\x02binary")
    git_repo.commit(at=_t(2026, 1, 10))
    git_repo.lines("app/core.py", 10, tag="b")
    git_repo.write_bytes("app/blob.bin", b"\x00\x09\x09changed")
    git_repo.commit(at=_t(2026, 2, 10))
    commits = history.read_history(git_repo.root)
    assert sum(f.binary for c in commits for f in c.files) == 2  # both commits carry it
    payload = report.build(git_repo.root, Options())
    paths = {f["path"] for f in payload["files"]}
    assert "app/core.py" in paths and "app/blob.bin" not in paths
    assert _totals(payload["cells"]) == _totals(payload["files"]) > 0


def test_no_commits_is_a_history_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history, "read_history", lambda repo: [])
    with pytest.raises(HistoryError, match="no commits"):
        report.build(tmp_path, Options())


def test_the_text_table_says_what_it_is_and_what_it_lacks(git_repo) -> None:
    _history_repo(git_repo)
    for i in range(mechanical.WIDE_FILES + 1):
        git_repo.lines(f"wide/f{i}.py", 4, tag="a")
    git_repo.commit(at=_t(2026, 8, 2))
    for i in range(mechanical.WIDE_FILES + 1):
        git_repo.lines(f"wide/f{i}.py", 4, tag="b")
    git_repo.commit(at=_t(2026, 8, 3))
    payload = report.build(git_repo.root, Options())
    payload["mechanical"] = payload["mechanical"] * 6  # more than the table lists
    text = report.text_table(payload, top=3)
    lines = text.splitlines()
    assert lines[0].startswith("jank: 7 commits (first-parent), by quarter;")
    assert lines[1] == ("churn only: run `hypergumbo survey` to add complexity, "
                        "callers and tests")
    assert "top 1 package-periods by churn per 1,000 lines (size floor 200 lines):" in text
    assert "  2026-Q2      app" in text
    assert "top 1 files by churn in the last 3 periods:" in text
    assert "6 mechanical commits left out (--include-mechanical changes this):" in text
    assert text.count("wide-symmetric") == 5 and " ..." in text
    assert "excluded lines: vendored 60" in text  # 50 created, 10 appended
