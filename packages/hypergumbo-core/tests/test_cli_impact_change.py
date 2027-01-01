# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/commands/impact.py, packages/hypergumbo-core/src/hypergumbo_core/commands/impact_change.py, packages/hypergumbo-core/src/hypergumbo_core/cli_parser.py
"""``hypergumbo impact`` with no symbol, run on a small repository.

The survey of the repository is a map written here and handed over in place of
a run; the two versions of the changed files are read by the real analyzers in
one test, and by a stand-in elsewhere.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.changed_files import ChangedFile, Changes
from hypergumbo_core.cli import main
from hypergumbo_core.commands import impact, impact_change
from hypergumbo_core.commands.impact_change import removed_definitions
from hypergumbo_core.schema import IMPACT_SCHEMA_VERSION, SCHEMA_VERSION
from test_changed_files import Repo
from test_impact_model import _edge, _node, _test

Row = dict[str, Any]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    """One function with a test, in a repository whose survey is written by hand."""
    repo = Repo(tmp_path / "repo")
    repo.commit(**{
        "app.py": "def merge():\n    return 1\n", "tests/test_app.py": "def test_merge():\n    merge()\n",
    })
    survey = tmp_path / "map.json"
    survey.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "nodes": [_node("merge", "app.py", 1, 2), _test("test_merge")],
        "edges": [_edge("test_merge", "merge", line=2)],
    }))
    monkeypatch.setattr(impact, "_get_or_run_analysis", lambda *a, **k: (survey, False, []))
    monkeypatch.setattr(impact_change, "plain_survey", lambda *a: pytest.fail("not needed"))
    return repo


def _run(capsys: pytest.CaptureFixture[str], *argv: str, code: int = 0) -> tuple[str, str]:
    capsys.readouterr()
    assert main(["impact", *argv]) == code
    out, err = capsys.readouterr()
    return out, err


def test_the_uncommitted_change(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.write(**{"app.py": "def merge():\n    x = 0; return 1\n"})
    answer = json.loads(_run(capsys, "--path", str(repo.root), "--format", "json")[0])
    assert answer["schema_version"] == IMPACT_SCHEMA_VERSION and answer["view"] == "impact"
    assert answer["status"] == "answered"
    assert answer["query"] == {"symbol": None, "since": "HEAD", "max_hops": 2, "limit": 10}
    assert answer["commit"] == repo.git("rev-parse", "HEAD")
    row, = answer["change"]["symbols"]["shown"]
    assert (row["name"], row["argument"], row["change"]) == ("merge", "merge", "edited")
    assert [t["name"] for t in answer["tests"]["listed"]["shown"]] == ["test_merge"]


def test_since_a_branch_with_the_folder_as_the_one_word(
    repo: Repo, capsys: pytest.CaptureFixture[str],
) -> None:
    repo.git("checkout", "-q", "-b", "mine")
    repo.commit(**{"app.py": "def merge():\n    x = 0; return 1\n"})
    out, _err = _run(capsys, "--since", "main", str(repo.root))
    assert out.startswith("1 file changed since main (") and "): 1 function or types, tests aside." in out
    assert "test_merge" in out


def test_no_change_is_an_answer(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    out, _err = _run(capsys, "--path", str(repo.root))
    assert out.startswith("Nothing in the files differs from HEAD (")
    document = json.loads(_run(capsys, "--path", str(repo.root), "--format", "json")[0])
    assert document["status"] == "no_changes"
    assert document["change"] is None and document["survey"] is None


@pytest.mark.parametrize(("argv", "said"), [
    (["--since", "nowhere"], "'nowhere' names no commit here"),
    (["--file", "app.py"], "--file needs a SYMBOL"),
    (["--input", "map.json"], "--input needs a SYMBOL"),
    (["merge", "--since", "main"], "--since asks about a change"),
])
def test_what_cannot_be_asked_exits_2(
    repo: Repo, capsys: pytest.CaptureFixture[str], argv: list[str], said: str,
) -> None:
    _out, err = _run(capsys, *argv, "--path", str(repo.root), code=2)
    assert said in err


def test_a_folder_that_is_no_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _out, err = _run(capsys, "--path", str(tmp_path), code=2)
    assert "is it a git repository with a commit?" in err


# ---- what was removed


def _edited(path: str, old: str, new: str) -> ChangedFile:
    return ChangedFile(path, "edited", (), (), old.encode(), new.encode(), True)


def test_removed_renamed_and_moved(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read by the real analyzers. A definition that only moved is not removed,
    and a type takes its methods with it."""
    monkeypatch.setenv("HYPERGUMBO_SCIP_PYTHON", "1")
    monkeypatch.delenv("HYPERGUMBO_SCIP_GO", raising=False)
    old = (
        "def stays():\n    pass\n\ndef old_name():\n    pass\n\ndef moved():\n    pass\n\n"
        "class Gone:\n    def put(self):\n        pass\n\n"
        "class Kept:\n    def lost(self):\n        pass\n\n    def left(self):\n        pass\n")
    new = ("def stays():\n    pass\n\ndef new_name():\n    pass\n\n"
           "class Kept:\n    def left(self):\n        pass\n")
    changes = Changes("c", (
        _edited("app.py", old, new),
        ChangedFile("other.py", "added", (), (), None, b"def moved():\n    pass\n", False),
        ChangedFile("gone.py", "deleted", (), (), b"def last():\n    pass\n", None, True)))
    assert removed_definitions(changes) == [
        (("app.py", "python", "function", "old_name"), 4),
        (("app.py", "python", "class", "Gone"), 10),
        (("app.py", "python", "method", "Kept.lost"), 15),
        (("gone.py", "python", "function", "last"), 1),
    ]
    assert os.environ["HYPERGUMBO_SCIP_PYTHON"] == "1"
    assert "HYPERGUMBO_SCIP_GO" not in os.environ


def test_lines_only_added_take_nothing_out() -> None:
    added = ChangedFile("a.py", "added", ((1, 1),), (), None, b"a = 1\n", False)
    assert removed_definitions(Changes("c", (added,))) == []
