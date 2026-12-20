# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules by which a recorded pass may stand in for a test file's run.

Every test here is about one way the stand-in could be wrong: a difference
not seen, a delta judged that should not be, a record trusted that should not
be, a line counted as covered that no surviving test ran.
"""
from __future__ import annotations

from hypergumbo_core import selection_index
from hypergumbo_core.graph_select import is_test_file
from hypergumbo_core.pass_cache import (
    FILLED_BY,
    SHARED_CONTEXT,
    KeptLines,
    carried,
    delta,
    from_json,
    gate_refusal,
    import_time_lines,
    is_inert,
    judge,
    keep,
    merged,
    passed_whole,
    refusal,
    skippable,
    to_import,
    to_json,
    users_by_context,
)
from hypergumbo_core.run_state import TreeState

#: Two commits as ``{path: token}``; ``c2`` changes ``a.py`` and adds ``n.py``.
_TREES = {
    "c1": {"a.py": "100644 a1", "b.py": "100644 b1", "gone.py": "100644 g1"},
    "c2": {"a.py": "100644 a2", "b.py": "100644 b1", "gone.py": "100644 g1",
           "n.py": "100644 n1"},
}


def _token_at(head: str, path: str) -> str | None:
    return _TREES[head].get(path)


def _committed(a: str, b: str) -> set[str]:
    left, right = _TREES[a], _TREES[b]
    return {p for p in set(left) | set(right) if left.get(p) != right.get(p)}


def _delta(a: TreeState, b: TreeState) -> dict:
    return delta(a, b, token_at=_token_at, committed=_committed)


class TestDelta:
    def test_the_same_state_differs_in_nothing(self) -> None:
        s = TreeState("c1", {"a.py": "100644 x"})
        assert _delta(s, s) == {}

    def test_two_clean_commits_differ_in_what_git_says(self) -> None:
        assert _delta(TreeState("c1"), TreeState("c2")) == {
            "a.py": ("100644 a1", "100644 a2"), "n.py": (None, "100644 n1")}

    def test_an_uncommitted_edit_is_a_difference(self) -> None:
        assert _delta(TreeState("c1"), TreeState("c1", {"b.py": "100644 b2"})) == {
            "b.py": ("100644 b1", "100644 b2")}

    def test_an_edit_that_was_then_committed_is_no_difference(self) -> None:
        """The run before the commit and the run after it saw the same bytes."""
        before = TreeState("c1", {"a.py": "100644 a2", "n.py": "100644 n1"})
        assert _delta(before, TreeState("c2")) == {}

    def test_an_edit_taken_back_is_a_difference(self) -> None:
        """A mutation check: the record was made on the mutant and the tree is
        clean again. The commit is the same; the file is not."""
        mutant = TreeState("c1", {"a.py": "100644 mutated"})
        assert _delta(mutant, TreeState("c1")) == {"a.py": ("100644 mutated", "100644 a1")}

    def test_a_mode_change_is_a_difference(self) -> None:
        assert _delta(TreeState("c1"), TreeState("c1", {"a.py": "100755 a1"})) == {
            "a.py": ("100644 a1", "100755 a1")}

    def test_a_deleted_file_differs_from_its_committed_content(self) -> None:
        assert _delta(TreeState("c1"), TreeState("c1", {"gone.py": None})) == {
            "gone.py": ("100644 g1", None)}

    def test_a_file_gone_on_both_sides_is_no_difference(self) -> None:
        a = TreeState("c1", {"gone.py": None})
        assert _delta(a, TreeState("c1", {"gone.py": None})) == {}

    def test_an_untracked_file_is_a_difference(self) -> None:
        assert _delta(TreeState("c1"), TreeState("c1", {"new.py": "100644 z"})) == {
            "new.py": (None, "100644 z")}


def _judge(differences: dict):
    return judge(differences, is_test_file=is_test_file)


_MOD = ("100644 a", "100644 b")


class TestJudge:
    def test_modified_test_files_are_judged(self) -> None:
        verdict = _judge({"pkg/tests/test_b.py": _MOD, "tests/test_a.py": _MOD})
        assert verdict.usable and verdict.why == ""
        assert verdict.modified_tests == ("pkg/tests/test_b.py", "tests/test_a.py")

    def test_nothing_changed_is_judged_and_modifies_nothing(self) -> None:
        verdict = _judge({})
        assert verdict.usable and verdict.modified_tests == ()

    def test_the_manifest_and_tracker_data_are_no_input_of_a_test(self) -> None:
        verdict = _judge({".ci/affected-tests.txt": _MOD,
                          ".agent/tracker-workspace/.ops/.WI-x.ops": (None, "100644 a")})
        assert verdict.usable and verdict.modified_tests == ()

    def test_a_source_file_makes_the_record_unusable(self) -> None:
        verdict = _judge({"pkg/src/p/a.py": _MOD, "tests/test_a.py": _MOD})
        assert not verdict.usable and verdict.modified_tests == ()
        assert verdict.why == "pkg/src/p/a.py differs and is not a test file"

    def test_what_tests_lean_on_is_not_a_test_file(self) -> None:
        """A conftest, a helper module, a fixture file, a baseline, a document
        and configuration can each change the outcome of tests nobody edited."""
        for path in ("pkg/tests/conftest.py", "pkg/tests/helpers.py", "pkg/tests/__init__.py",
                     "tests/fixtures/sample.json", ".ci/mypy-strict-baseline.json",
                     "docs/hypergumbo-spec.md", "pyproject.toml", "scripts/smart-test"):
            verdict = _judge({path: _MOD})
            assert not verdict.usable and path in verdict.why, path

    def test_a_test_file_added_or_deleted_makes_the_record_unusable(self) -> None:
        """Tests exist that look at the SET of test files (one globs
        ``tests/test_*.py`` and reads every header), and no record names them."""
        added = _judge({"tests/test_new.py": (None, "100644 a")})
        deleted = _judge({"tests/test_old.py": ("100644 a", None)})
        assert not added.usable and added.why == "tests/test_new.py was added or deleted"
        assert not deleted.usable and "tests/test_old.py" in deleted.why

    def test_the_file_names_pytest_collects_are_test_files(self) -> None:
        assert _judge({"pkg/tests/BRANCHES_test_x.py": _MOD}).modified_tests == (
            "pkg/tests/BRANCHES_test_x.py",)


class TestIsInert:
    def test_only_the_manifest_and_tracker_ops(self) -> None:
        assert is_inert(".ci/affected-tests.txt")
        assert is_inert(".agent/tracker/.ops/.INV-x.ops")
        assert not is_inert(".ci/coverage-only-deps.txt")
        assert not is_inert("tests/fixtures/x.ops"), "a file that merely ends .ops"
        assert not is_inert(".ops/notes.txt")


_ROW = {
    "state": "s1", "differing": {}, "environment": "e1", "kept": "k1", "root": "/r",
    "ran_files": ["t/test_a.py", "t/test_b.py", "t/test_c.py", "t/test_d.py"],
    "failed": ["t/test_b.py::TestK::test_x"],
    "outcome": {"complete": True, "stopped": None, "crashed_workers": 0, "to_run": 9,
                "not_reported_files": [], "deselected_files": ["t/test_d.py"]},
}


class TestRefusal:
    def test_a_complete_record_of_this_environment_is_asked(self) -> None:
        assert refusal(_ROW, environment="e1", root="/r") is None

    def test_another_checkouts_record_is_not_asked(self) -> None:
        """A worktree's tests can import the main checkout's installed code."""
        assert refusal(_ROW, environment="e1", root="/wt") == "it was made in another checkout"
        older = {k: v for k, v in _ROW.items() if k != "root"}
        assert refusal(older, environment="e1", root="/r") is not None

    def test_an_older_row_names_no_tree(self) -> None:
        for missing in ("state", "differing"):
            row = {k: v for k, v in _ROW.items() if k != missing}
            assert refusal(row, environment="e1", root="/r") == "it does not name the tree it started on"
        assert refusal({**_ROW, "state": None}, environment="e1", root="/r") is not None

    def test_another_environment_answered_another_question(self) -> None:
        assert refusal(_ROW, environment="e2", root="/r") == "it was made under another environment"
        assert refusal({**_ROW, "environment": None}, environment="e2", root="/r") is not None

    def test_a_stopped_run_is_still_asked(self) -> None:
        """The files that had finished are known (``passed_whole`` leaves out
        the ones cut off), and a red run is the one whose rerun is worth
        sparing."""
        stopped = {**_ROW, "outcome": {**_ROW["outcome"], "complete": False,
                                       "stopped": "fail-grace: stopped 15s after the first failure",
                                       "not_reported_files": ["t/test_c.py"]}}
        assert refusal(stopped, environment="e1", root="/r") is None
        assert passed_whole(stopped) == {"t/test_a.py"}

    def test_a_record_that_does_not_say_which_tests_reported_is_not(self) -> None:
        unknown = {**_ROW, "outcome": {**_ROW["outcome"], "not_reported_files": None}}
        for row in (unknown, {**_ROW, "outcome": None}):
            assert refusal(row, environment="e1", root="/r") == (
                "it does not say which tests reported")

    def test_an_interrupted_run_vouches_for_nothing(self) -> None:
        """Interrupted from outside, a session ends without its workers
        reporting what they deselected. A stop the session made itself is
        orderly and names its own reason (the test above)."""
        cut = {**_ROW, "outcome": {**_ROW["outcome"], "complete": False,
                                   "stopped": "interrupted"}}
        assert refusal(cut, environment="e1", root="/r") == "its run was interrupted"

    def test_a_run_that_lost_a_worker_lost_its_coverage(self) -> None:
        crashed = {**_ROW, "outcome": {**_ROW["outcome"], "crashed_workers": 1}}
        assert refusal(crashed, environment="e1", root="/r") == "a worker died during its run"

    def test_a_record_without_kept_coverage_cannot_feed_the_gate(self) -> None:
        row = {k: v for k, v in _ROW.items() if k != "kept"}
        assert refusal(row, environment="e1", root="/r") == "it kept no coverage"


class TestPassedWhole:
    def test_a_failed_file_and_a_file_with_a_deselected_test_did_not(self) -> None:
        assert passed_whole(_ROW) == {"t/test_a.py", "t/test_c.py"}

    def test_a_file_the_record_itself_skipped_is_vouched_for(self) -> None:
        """A run that skipped files on an earlier record passes them on, or
        the next run would have to run them all again."""
        row = {**_ROW, "skipped": {"files": ["t/test_e.py"], "state": "s0", "at": "then"}}
        assert passed_whole(row) == {"t/test_a.py", "t/test_c.py", "t/test_e.py"}
        assert passed_whole({**_ROW, "skipped": {"files": None}}) == {"t/test_a.py", "t/test_c.py"}

    def test_a_file_with_a_test_that_never_reported_did_not(self) -> None:
        row = {**_ROW, "outcome": {**_ROW["outcome"], "not_reported_files": ["t/test_c.py"]}}
        assert passed_whole(row) == {"t/test_a.py"}

    def test_a_row_that_does_not_say_vouches_for_no_file(self) -> None:
        """No junit report, no outcome, or a collection that never finished."""
        assert passed_whole({**_ROW, "ran_files": None}) == frozenset()
        assert passed_whole({**_ROW, "failed": None}) == frozenset()
        assert passed_whole({**_ROW, "outcome": None}) == frozenset()
        unknown = {**_ROW, "outcome": {**_ROW["outcome"], "not_reported_files": None}}
        assert passed_whole(unknown) == frozenset()
        assert passed_whole({**_ROW, "outcome": {"complete": True}}) == frozenset()


class TestSkippable:
    def test_good_and_not_reached_in_the_order_selected(self) -> None:
        assert skippable(["t/c.py", "t/a.py", "t/b.py", "t/new.py"],
                         good={"t/a.py", "t/b.py", "t/c.py"},
                         affected={"t/b.py"}) == ["t/c.py", "t/a.py"]


_ROWS = [
    ("src/hub.py", "", [1, 2, 3]),
    ("src/hub.py", "t/test_a.py::test_one|run", [10, 11]),
    ("src/hub.py", "t/test_a.py::TestK::test_two|setup", [12]),
    ("src/hub.py", "t/test_b.py::test_p[x|y]|run", [20]),
    ("src/hub.py", "|shared|fixture|t::big", [30, 31]),
    ("src/leaf.py", "", [1]),
    ("src/leaf.py", "t/test_b.py::test_q|teardown", [5]),
    ("src/other.py", "t/test_a.py::test_one|run", [7]),
]
_GATED = {"src/hub.py", "src/leaf.py"}


class TestKeep:
    def test_lines_go_to_the_test_file_whatever_the_phase(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert kept.by_test == {
            "src/hub.py": {"t/test_a.py": {10, 11, 12}, "t/test_b.py": {20}},
            "src/leaf.py": {"t/test_b.py": {5}},
        }
        assert kept.at_import == {"src/hub.py": {1, 2, 3}, "src/leaf.py": {1}}

    def test_a_file_the_gate_does_not_read_is_not_kept(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert "src/other.py" not in kept.by_test and "src/other.py" not in kept.measured

    def test_the_record_says_what_it_was_kept_for_and_what_the_run_measured(self) -> None:
        """A gated file no row names was not measured: a whole run's report
        leaves it out. One named only under a shared context was."""
        rows = [*_ROWS, ("src/only_shared.py", "|shared|cache|src/only_shared.py::f", [3])]
        gated = {*_GATED, "src/only_shared.py", "src/never_imported.py"}
        kept = keep(rows, gated)
        assert kept.gated == gated
        assert kept.measured == {"src/hub.py", "src/leaf.py", "src/only_shared.py"}
        assert "src/only_shared.py" not in kept.by_test

    def test_a_shared_context_is_no_test_file(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert all(30 not in lines for lines in kept.by_test["src/hub.py"].values())
        assert 30 not in kept.at_import["src/hub.py"]


#: Lines 1 to 3 of hub.py and line 1 of leaf.py are top-level statements.
_TOP = {"src/hub.py": {1, 2, 3}, "src/leaf.py": {1}}


class TestCarried:
    def test_a_skipped_file_brings_its_lines_and_the_modules_import_lines(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert carried(kept, {"t/test_a.py"}, _TOP) == {"src/hub.py": {1, 2, 3, 10, 11, 12}}

    def test_import_lines_come_only_with_a_skipped_file_that_ran_the_module(self) -> None:
        """Nothing skipped ran ``leaf.py``: whether a whole run imports it now
        depends on the files that do run, so its import lines are theirs to
        show."""
        kept = keep(_ROWS, _GATED)
        assert "src/leaf.py" not in carried(kept, {"t/test_a.py"}, _TOP)
        assert carried(kept, {"t/test_b.py"}, _TOP) == {
            "src/hub.py": {1, 2, 3, 20}, "src/leaf.py": {1, 5}}

    def test_a_body_run_at_collection_is_not_an_import_line(self) -> None:
        """Another test file called ``build()`` while it was being collected:
        lines 5 and 6 ran under no test. If that file is edited and stops
        calling it, a whole run no longer runs them, so they are never lent;
        the top-level lines are."""
        rows = [("src/m.py", "", [1, 4, 5, 6]), ("src/m.py", "t/test_t.py::test_g|run", [2])]
        kept = keep(rows, {"src/m.py"})
        assert carried(kept, {"t/test_t.py"}, {"src/m.py": {1, 2, 4}}) == {"src/m.py": {1, 2, 4}}

    def test_with_no_reading_of_the_source_no_import_line_is_lent(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert carried(kept, {"t/test_a.py"}, {}) == {"src/hub.py": {10, 11, 12}}

    def test_nothing_skipped_carries_nothing(self) -> None:
        assert carried(keep(_ROWS, _GATED), set(), _TOP) == {}
        assert carried(keep(_ROWS, _GATED), {"t/test_unknown.py"}, _TOP) == {}


class TestImportTimeLines:
    _SOURCE = """import os
X = 1

@decorate
def f(a,
      b=compute()):
    \"\"\"doc\"\"\"
    return a

class K:
    Y = 2
    def m(self):
        def inner():
            return 3
        return inner
async def one(): return 1
Z = lambda: (
    4
)
if X:
    W = f(1, 2)
"""

    def test_everything_but_the_bodies_of_functions(self) -> None:
        lines = import_time_lines(self._SOURCE)
        assert {1, 2, 4, 5, 6, 10, 11, 12, 16, 17, 19, 20, 21} <= lines
        assert not lines & {7, 8, 13, 14, 15, 18}, "bodies, a nested def, a lambda's body"

    def test_a_decorator_of_a_bodys_first_statement_is_part_of_the_body(self) -> None:
        """A decorated statement's line number is its ``def`` or ``class``
        line; its decorators above it run when the body runs."""
        source = ("def deco(fn):\n    @wraps(fn)\n    def wrapper():\n        return fn()\n"
                  "    return wrapper\nclass K:\n    def m(self):\n        @staticmethod\n"
                  "        @other\n        class X: pass\n")
        assert sorted(import_time_lines(source)) == [1, 6, 7]

    def test_text_that_does_not_parse_has_none(self) -> None:
        assert import_time_lines("def broken(:\n") == frozenset()
        assert import_time_lines("x = 1\x00") == frozenset()

    def test_an_empty_module_has_none(self) -> None:
        assert import_time_lines("") == frozenset()


#: The shared contexts of ``_ROWS``-like data and the test files recorded
#: using each. ``|shared|cache|...::g`` is used by test_a alone, the fixture
#: by test_a and test_b.
_FIXTURE, _CACHE = "|shared|fixture|t::big", "|shared|cache|src/hub.py::g"
_SHARED_ROWS = [*_ROWS, ("src/hub.py", _CACHE, [40, 41]), ("src/leaf.py", _CACHE, [8])]
_USERS = {_FIXTURE: {"t/test_a.py", "t/test_b.py"}, _CACHE: {"t/test_a.py"}}


class TestUsersByContext:
    def test_each_context_names_the_test_files_whose_tests_used_it(self) -> None:
        used = {"t/test_a.py::test_one": [_FIXTURE, _CACHE],
                "t/test_a.py::TestK::test_two[x::y]": [_CACHE],
                "t/test_b.py::test_p": [_FIXTURE], "t/test_c.py::test_n": []}
        assert users_by_context(used) == _USERS


class TestSharedWork:
    """Lines run inside a shared fixture or a cached function belong to every
    test recorded using it. They are lent only when every one of those tests
    is in a skipped file: a context is one per fixture or function, not per
    argument, so a user that runs again may have filled lines no skipped
    file would."""

    def test_a_record_keeps_shared_lines_by_context_with_their_users(self) -> None:
        kept = keep(_SHARED_ROWS, _GATED, _USERS)
        assert kept.shared == {"src/hub.py": {_FIXTURE: {30, 31}, _CACHE: {40, 41}},
                               "src/leaf.py": {_CACHE: {8}}}
        assert kept.users == _USERS
        assert all(40 not in lines for lines in kept.by_test["src/hub.py"].values())

    def test_a_context_nobody_is_recorded_using_is_not_kept(self) -> None:
        kept = keep(_SHARED_ROWS, _GATED, {_CACHE: {"t/test_a.py"}})
        assert kept.shared == {"src/hub.py": {_CACHE: {40, 41}}, "src/leaf.py": {_CACHE: {8}}}
        assert keep(_SHARED_ROWS, _GATED).shared == {}, "no record of users: nothing kept"

    def test_lent_when_every_user_is_skipped(self) -> None:
        kept = keep(_SHARED_ROWS, _GATED, _USERS)
        assert carried(kept, {"t/test_a.py", "t/test_b.py"}, _TOP) == {
            "src/hub.py": {1, 2, 3, 10, 11, 12, 20, 30, 31, 40, 41},
            "src/leaf.py": {1, 5, 8}}

    def test_not_lent_when_a_user_runs_again(self) -> None:
        """test_b runs: the fixture's lines are its run's to show; the cache,
        used by test_a alone, is still lent."""
        kept = keep(_SHARED_ROWS, _GATED, _USERS)
        assert carried(kept, {"t/test_a.py"}, _TOP) == {
            "src/hub.py": {1, 2, 3, 10, 11, 12, 40, 41}, "src/leaf.py": {8}}

    def test_a_module_only_shared_work_ran_is_lent_its_lines_alone(self) -> None:
        """No skipped file ran a line of leaf.py in its own tests: its shared
        lines come, its import lines do not."""
        kept = keep(_SHARED_ROWS, _GATED, _USERS)
        assert carried(kept, {"t/test_a.py"}, _TOP)["src/leaf.py"] == {8}

    def test_the_next_record_keeps_old_shared_work_only_if_it_was_lendable(self) -> None:
        old = keep(_SHARED_ROWS, _GATED, _USERS)
        fresh = keep([("src/hub.py", "t/test_b.py::test_p|run", [20]),
                      ("src/hub.py", _FIXTURE, [30])], _GATED, {_FIXTURE: {"t/test_b.py"}})
        both = merged(fresh, old, skipped={"t/test_a.py"})
        assert both.shared == {"src/hub.py": {_FIXTURE: {30}, _CACHE: {40, 41}},
                               "src/leaf.py": {_CACHE: {8}}}, (
            "the fixture's old line 31 was filled with test_b as a user, and test_b ran again")
        assert both.users == {_FIXTURE: {"t/test_b.py"}, _CACHE: {"t/test_a.py"}}

    def test_a_round_trip_keeps_shared_work(self) -> None:
        kept = keep(_SHARED_ROWS, _GATED, _USERS)
        assert from_json(to_json(kept)) == kept
        assert to_json(kept)["users"] == {_CACHE: ["t/test_a.py"],
                                          _FIXTURE: ["t/test_a.py", "t/test_b.py"]}


#: One cached function filled twice, each fill inside a test of its own
#: file: test_a's fill took a path (line 41) test_b's did not.
_BY_A, _BY_B = _CACHE + FILLED_BY + "t/test_a.py", _CACHE + FILLED_BY + "t/test_b.py"
_FILLED_ROWS = [*_ROWS, ("src/hub.py", _BY_A, [40, 41]), ("src/hub.py", _BY_B, [40])]
_BOTH_USE = {_CACHE: {"t/test_a.py", "t/test_b.py"}}


class TestFilledBy:
    """A fill done inside a test is named with that test's file. Its lines
    are lent whenever that file is skipped, though another user of the
    function runs again: the skipped file's own run filled them, the claim
    the record makes for the lines its tests ran."""

    def test_the_prefix_and_the_filler_mark_are_the_selection_index_s(self) -> None:
        assert (SHARED_CONTEXT, FILLED_BY) == (selection_index.SHARED_CONTEXT,
                                               selection_index.FILLED_BY)

    def test_each_fill_is_kept_with_the_users_of_its_function(self) -> None:
        kept = keep(_FILLED_ROWS, _GATED, _BOTH_USE)
        assert kept.shared == {"src/hub.py": {_BY_A: {40, 41}, _BY_B: {40}}}
        assert kept.users == {_BY_A: {"t/test_a.py", "t/test_b.py"},
                              _BY_B: {"t/test_a.py", "t/test_b.py"}}

    def test_a_skipped_filler_s_lines_are_lent_while_another_user_runs(self) -> None:
        kept = keep(_FILLED_ROWS, _GATED, _BOTH_USE)
        assert carried(kept, {"t/test_a.py"}, _TOP)["src/hub.py"] >= {40, 41}

    def test_a_filler_that_runs_again_shows_its_own_lines(self) -> None:
        kept = keep(_FILLED_ROWS, _GATED, _BOTH_USE)
        lent = carried(kept, {"t/test_b.py"}, _TOP)["src/hub.py"]
        assert 40 in lent and 41 not in lent

    def test_a_fill_whose_function_nobody_is_recorded_using_is_not_kept(self) -> None:
        assert keep(_FILLED_ROWS, _GATED, {}).shared == {}

    def test_a_record_that_names_no_users_lends_nothing(self) -> None:
        """A record read back without its users (``from_json`` of data that
        lacks them) lends neither a fill nor work named with no filler."""
        kept = keep(_FILLED_ROWS, _GATED, _BOTH_USE)
        bare = from_json({**to_json(kept), "users": {}})
        assert bare.shared == kept.shared and bare.users == {}
        assert 41 not in carried(bare, {"t/test_a.py", "t/test_b.py"}, _TOP).get("src/hub.py", set())

    def test_the_next_record_keeps_a_skipped_filler_s_fill(self) -> None:
        old = keep(_FILLED_ROWS, _GATED, _BOTH_USE)
        fresh = keep([("src/hub.py", "t/test_b.py::test_p|run", [20]),
                      ("src/hub.py", _BY_B, [40])], _GATED, {_CACHE: {"t/test_b.py"}})
        both = merged(fresh, old, skipped={"t/test_a.py"})
        assert both.shared == {"src/hub.py": {_BY_A: {40, 41}, _BY_B: {40}}}
        assert carried(both, {"t/test_a.py"}, _TOP)["src/hub.py"] >= {40, 41}


class TestToImport:
    """A line run under no test that the module's text does not show to run
    at import (a decorator's body, a cached function called at top level) is
    lent only if importing the module now runs it. The modules to import are
    those a skipped file ran a line of, and only when one of them holds such
    a line."""

    def test_every_module_a_skipped_file_ran_when_one_has_more_than_its_text_shows(self) -> None:
        rows = [*_ROWS, ("src/leaf.py", "", [1, 3])]
        kept = keep(rows, _GATED)
        assert to_import(kept, {"t/test_b.py"}, _TOP) == ["src/hub.py", "src/leaf.py"]
        assert to_import(kept, {"t/test_a.py"}, _TOP) == [], "nothing skipped ran leaf.py"

    def test_nothing_when_the_text_shows_every_such_line(self) -> None:
        assert to_import(keep(_ROWS, _GATED), {"t/test_a.py", "t/test_b.py"}, _TOP) == []


class TestGateRefusal:
    def test_a_record_kept_for_every_file_the_gate_reads_is_used(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert gate_refusal(kept, _GATED) is None
        assert gate_refusal(kept, {"src/hub.py"}) is None, "a narrower gate is covered"
        assert gate_refusal(kept, set()) is None

    def test_a_file_the_record_knows_nothing_of_would_pass_as_no_data(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert gate_refusal(kept, {*_GATED, "src/b_new.py", "src/a_new.py"}) == (
            "it kept no coverage for src/a_new.py, which the gate reads now")

    def test_a_kept_part_that_does_not_say_what_it_was_kept_for_is_not_used(self) -> None:
        """One stored before the record said so."""
        older = from_json({"by_test": {"src/hub.py": {"t.py": [[1, 1]]}}, "at_import": {}})
        assert gate_refusal(older, {"src/hub.py"}) is not None


class TestMerged:
    def test_the_next_record_keeps_the_skipped_files_lines_too(self) -> None:
        old = keep(_ROWS, _GATED)
        fresh = keep([("src/hub.py", "", [1, 2]),
                      ("src/hub.py", "t/test_a.py::test_one|run", [10])], _GATED)
        both = merged(fresh, old, skipped={"t/test_b.py"})
        assert both.by_test == {
            "src/hub.py": {"t/test_a.py": {10}, "t/test_b.py": {20}},
            "src/leaf.py": {"t/test_b.py": {5}},
        }
        assert both.at_import == {"src/hub.py": {1, 2, 3}, "src/leaf.py": {1}}
        assert both.gated == _GATED
        assert both.measured == {"src/hub.py", "src/leaf.py"}, (
            "leaf.py was measured by the skipped file's run: the gate must still see it")

    def test_a_file_that_ran_again_is_this_runs_and_not_the_old_records(self) -> None:
        """``test_a.py`` ran lines 11 and 12 before and no longer does."""
        old = keep(_ROWS, _GATED)
        fresh = keep([("src/hub.py", "t/test_a.py::test_one|run", [10])], _GATED)
        both = merged(fresh, old, skipped={"t/test_b.py"})
        assert both.by_test["src/hub.py"]["t/test_a.py"] == {10}

    def test_nothing_skipped_is_this_run_alone(self) -> None:
        fresh = keep(_ROWS[:2], _GATED)
        assert merged(fresh, keep(_ROWS, _GATED), skipped=set()) == fresh


class TestJson:
    def test_a_round_trip_keeps_every_line(self) -> None:
        kept = keep(_ROWS, _GATED)
        assert from_json(to_json(kept)) == kept

    def test_lines_are_stored_as_runs(self) -> None:
        kept = KeptLines({"s.py": {"t.py": frozenset({1, 2, 3, 7, 9, 10})}},
                         {"s.py": frozenset({4})})
        assert to_json(kept) == {
            "by_test": {"s.py": {"t.py": [[1, 3], [7, 7], [9, 10]]}},
            "at_import": {"s.py": [[4, 4]]},
            "gated": [], "measured": [], "shared": {}, "users": {},
        }
        full = to_json(keep(_ROWS, _GATED))
        assert full["gated"] == ["src/hub.py", "src/leaf.py"] == full["measured"]

    def test_what_is_not_of_that_shape_reads_as_nothing_kept(self) -> None:
        assert from_json({}) == KeptLines()
        assert from_json({"by_test": [], "at_import": {}}) == KeptLines()
        assert from_json({"by_test": {}, "at_import": {}, "gated": "x", "measured": 3}) == KeptLines()
        odd = from_json({"by_test": {"s.py": {"t.py": "x"}, "u.py": 3},
                         "at_import": {"s.py": [[1, 2], "bad", [3]]}})
        assert odd.by_test == {"s.py": {"t.py": frozenset()}}
        assert odd.at_import == {"s.py": {1, 2}}
