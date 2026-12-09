# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the shadow phase's durable evidence log.

WHAT THESE PROTECT is the honesty of a verdict that will later be used to
justify letting a selector DROP tests. Three ways this could quietly lie, one
class each:

  * counting raw misses as the criterion — a green run can miss dozens of
    files and lose nothing, so that would reject the selector on its first ordinary day
  * counting observations that rest on nothing (cold index, all-new code) —
    they report every test as a miss AND advance the commit counter
  * treating "no failure data" as "nothing failed" — the difference between
    not looking and looking and finding nothing

The append-only property has its own test because a log overwritten every
run accumulates no evidence, which is the failure this module exists to
prevent.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Sequence

import gzip

from hypergumbo_core.selection_log import (
    DEFAULT_MIN_COMMITS,
    SELECTOR_FILES,
    STALE_GRAPH_MIN_COMMITS,
    STATEMENT_BAR,
    append_observation,
    append_run_record,
    append_stale_graph_observation,
    evaluate,
    evaluate_stale_graph,
    evaluate_statement_bar,
    load_kept,
    load_observations,
    order_facts,
    outcome_facts,
    sliceable_sources,
    sliced_test_files,
    stale_graph_row,
    store_kept,
    store_snapshot,
)
from hypergumbo_core.selection_index import Selection
from hypergumbo_core.selection_shadow import compare


def _report(*, cov=("a.py::t1",), actual=("a.py",), failed=None,
            changed=("src.py",), unknown=()):
    return compare(
        Selection(
            tests=frozenset(cov), changed_blocks=frozenset(),
            new_blocks=frozenset(), unknown_paths=frozenset(unknown),
            unmeasured=frozenset(), missing_paths=frozenset(),
        ),
        actual_files=actual, changed_files=changed, failed=failed,
    )


def _row(**kw) -> dict:
    base = {"sha": "abc123", "informative": True, "trustworthy": True,
            "dangerous_misses": []}
    base.update(kw)
    return base


class TestAppendOnly:
    """An output overwritten every run lets no evidence accumulate, so every
    append keeps the lines before it."""

    def test_a_second_observation_does_not_replace_the_first(
        self, tmp_path,
    ) -> None:
        log = tmp_path / "obs.jsonl"
        append_observation(log, _report(), sha="aaa")
        append_observation(log, _report(), sha="bbb")
        assert [r["sha"] for r in load_observations(log)] == ["aaa", "bbb"]

    def test_a_missing_log_is_empty_not_an_error(self, tmp_path) -> None:
        assert load_observations(tmp_path / "nope.jsonl") == []

    def test_a_truncated_final_line_does_not_destroy_the_history(
        self, tmp_path,
    ) -> None:
        """An interrupted run can leave a half-written line. The whole history
        must survive it — this log is written by a tool that must never break
        the run it rides along on."""
        log = tmp_path / "obs.jsonl"
        append_observation(log, _report(), sha="aaa")
        with log.open("a") as fh:
            fh.write('{"sha": "bbb", "informa')
        assert [r["sha"] for r in load_observations(log)] == ["aaa"]

    def test_blank_lines_are_skipped(self, tmp_path) -> None:
        """An append that raced a truncation, or a hand-edited log, can leave a
        bare newline. It is not an observation and must not parse as one."""
        log = tmp_path / "obs.jsonl"
        append_observation(log, _report(), sha="aaa")
        with log.open("a") as fh:
            fh.write("\n   \n")
        append_observation(log, _report(), sha="bbb")
        assert [r["sha"] for r in load_observations(log)] == ["aaa", "bbb"]

    def test_no_failure_data_is_recorded_as_null_not_empty(
        self, tmp_path,
    ) -> None:
        """``[]`` would read as "looked, found nothing". ``null`` says "did not
        look", and the difference decides whether the run is evidence."""
        log = tmp_path / "obs.jsonl"
        append_observation(log, _report(failed=None), sha="aaa")
        assert json.loads(log.read_text())["dangerous_misses"] is None


class TestTheCriterionIsFailures:
    def test_many_misses_with_no_failures_is_not_disqualifying(self) -> None:
        """The normal green run. Counting raw misses would reject the selector
        immediately and permanently."""
        rows = [_row(sha=f"c{i}", missed_by_coverage=[f"f{j}.py" for j in range(87)])
                for i in range(DEFAULT_MIN_COMMITS)]
        ev = evaluate(rows)
        assert ev.verdict == "met"

    def test_one_dangerous_miss_disqualifies_regardless_of_volume(self) -> None:
        """A single confirmed miss that FAILED is not offset by any number of
        clean runs, so it is checked before the commit count."""
        rows = [_row(sha=f"c{i}") for i in range(DEFAULT_MIN_COMMITS)]
        rows.append(_row(sha="bad", dangerous_misses=["b.py::t9"]))
        ev = evaluate(rows)
        assert ev.verdict == "disqualified"
        assert ("bad", "b.py::t9") in ev.dangerous

    def test_too_few_commits_is_insufficient_not_met(self) -> None:
        ev = evaluate([_row(sha=f"c{i}") for i in range(3)])
        assert ev.verdict == "insufficient"

    def test_repeat_runs_on_one_commit_count_once(self) -> None:
        """Otherwise re-running smart-test 30 times on one commit would satisfy
        a criterion that is about breadth of change, not repetition."""
        ev = evaluate([_row(sha="same") for _ in range(DEFAULT_MIN_COMMITS)])
        assert ev.commits == 1
        assert ev.verdict == "insufficient"


class TestObservationsThatRestOnNothing:
    def test_a_collapsed_join_is_not_evidence_either(self) -> None:
        """A shadow that reads another run's junit (run BEFORE the suite, it
        finds the PREVIOUS run's) joins almost nothing, and its failure set
        belongs to a different commit. Such a row shows zero dangerous misses
        and would supply clean-looking evidence for free."""
        rows = [_row(sha=f"c{i}", trustworthy=False)
                for i in range(DEFAULT_MIN_COMMITS)]
        ev = evaluate(rows)
        assert ev.commits == 0
        assert ev.verdict == "insufficient"

    def test_uninformative_rows_do_not_advance_the_commit_count(self) -> None:
        """A cold index selects nothing and 'misses' everything. Letting those
        advance the counter would reach the threshold with no evidence."""
        rows = [_row(sha=f"c{i}", informative=False, trustworthy=False)
                for i in range(DEFAULT_MIN_COMMITS)]
        ev = evaluate(rows)
        assert ev.commits == 0
        assert ev.verdict == "insufficient"

    def test_the_informative_rate_is_reported(self) -> None:
        """If most observations are disqualified, "30 commits" is a far longer
        wait than it sounds, and that must be visible rather than discovered."""
        ev = evaluate([_row(sha="a"),
                       _row(sha="b", informative=False, trustworthy=False)])
        assert ev.informative_rate == 0.5
        assert "50%" in ev.summary()

    def test_rows_without_failure_data_are_counted_separately(self) -> None:
        """Not evidence for OR against — but if every row lands here the
        verdict is vacuous, so the count is surfaced."""
        ev = evaluate([_row(sha="a", dangerous_misses=None)])
        assert ev.unjudgeable == 1
        assert not ev.dangerous


class TestSummaryIsReadable:
    def test_it_names_the_verdict_and_the_offending_tests(self) -> None:
        ev = evaluate([_row(sha="deadbeefcafe", dangerous_misses=["b.py::t9"])])
        text = ev.summary()
        assert "DISQUALIFIED" in text
        assert "b.py::t9" in text
        assert "deadbeefcafe"[:12] in text

    def test_an_empty_log_does_not_divide_by_zero(self) -> None:
        ev = evaluate([])
        assert ev.informative_rate == 0.0
        assert ev.verdict == "insufficient"


def test_end_to_end_append_then_evaluate(tmp_path: Path) -> None:
    """The real path: build reports, append them, read them back, judge."""
    log = tmp_path / "obs.jsonl"
    append_observation(log, _report(failed=set()), sha="c1")
    append_observation(
        log,
        _report(cov=("a.py::t1",), actual=("a.py", "b.py"),
                failed={"b.py::t9"}),
        sha="c2")
    ev = evaluate(load_observations(log))
    assert ev.observations == 2
    assert ev.verdict == "disqualified", ev.summary()
    assert ev.dangerous == (("c2", "b.py::t9"),)


class TestSliceOutput:
    """Both walks are read by one rule; a rule that read them differently
    would manufacture a difference between identical answers."""

    def test_test_files_are_kept_and_made_repo_relative(self) -> None:
        lines = [
            "/repo/packages/core/tests/test_a.py",
            "packages/core/tests/BRANCHES_test_b.py",
            "/repo/packages/core/src/core/a.py",
            "/repo/packages/core/tests/helper.py",
            "",
            "/elsewhere/packages/x/tests/test_c.py",
        ]
        assert sliced_test_files(lines, "/repo/") == {
            "packages/core/tests/test_a.py",
            "packages/core/tests/BRANCHES_test_b.py",
            "/elsewhere/packages/x/tests/test_c.py",
        }

    def test_only_package_source_seeds_the_slice(self) -> None:
        assert sliceable_sources([
            "packages/core/src/core/a.py", "packages/core/tests/test_a.py",
            "scripts/smart-test", "docs/x.md", "packages/core/src/core/data.yaml",
        ]) == {"packages/core/src/core/a.py"}


class TestStaleGraphRow:
    def test_a_fresh_only_file_the_change_edited_is_not_a_loss(self) -> None:
        row = stale_graph_row(
            fresh=["t/test_a.py", "t/test_new.py", "t/test_lost.py"],
            stale=["t/test_a.py", "t/test_extra.py"],
            edited_tests=["t/test_new.py"], head="abc", at="now",
            changed_source=["p/src/b.py", "p/src/a.py"],
            graph={"survey": "s", "age_commits": 2},
            fresh_seconds=300.0, stale_seconds=5.0,
        )
        assert row["fresh_only"] == ["t/test_lost.py", "t/test_new.py"]
        assert row["fresh_only_unedited"] == ["t/test_lost.py"]
        assert row["stale_only"] == ["t/test_extra.py"]
        assert row["changed_source"] == ["p/src/a.py", "p/src/b.py"]
        assert row["graph"] == {"survey": "s", "age_commits": 2}
        assert (row["fresh_seconds"], row["stale_seconds"]) == (300.0, 5.0)

    def test_no_comparison_is_null_not_empty(self) -> None:
        """A stale walk that named nothing and a stale walk that never ran must
        not look alike: the second is no evidence at all."""
        none = stale_graph_row(fresh=["t/test_a.py"], stale=None, edited_tests=[],
                               head="abc", at="now", why_no_comparison="no older graph")
        empty = stale_graph_row(fresh=["t/test_a.py"], stale=[], edited_tests=[],
                                head="abc", at="now")
        assert none["stale"] is None and none["fresh_only_unedited"] is None
        assert none["why_no_comparison"] == "no older graph"
        assert empty["stale"] == [] and empty["fresh_only_unedited"] == ["t/test_a.py"]


class TestStaleGraphVerdict:
    def _row(self, head: str, lost=()) -> dict:
        return stale_graph_row(fresh=["t/test_a.py", *lost], stale=["t/test_a.py"],
                               edited_tests=[], head=head, at="now")

    def test_one_lost_test_file_disqualifies_whatever_else_agreed(self, tmp_path) -> None:
        log = tmp_path / "stale.jsonl"
        for n in range(STALE_GRAPH_MIN_COMMITS):
            append_stale_graph_observation(log, self._row(f"c{n}"))
        append_stale_graph_observation(log, self._row("bad", lost=["t/test_lost.py"]))
        ev = evaluate_stale_graph(load_observations(log))
        assert ev.verdict == "disqualified"
        assert ev.lost == (("bad", "t/test_lost.py"),)
        assert "bad" in ev.summary() and "t/test_lost.py" in ev.summary()

    def test_the_floor_counts_distinct_commits_that_were_compared(self) -> None:
        """Repeats on one commit and rows without a comparison add nothing."""
        rows = [self._row("same")] * 40
        rows += [stale_graph_row(fresh=["t/test_a.py"], stale=None, edited_tests=[],
                                 head=f"n{n}", at="now", why_no_comparison="x")
                 for n in range(40)]
        ev = evaluate_stale_graph(rows)
        assert (ev.observations, ev.compared, ev.commits) == (80, 40, 1)
        assert ev.verdict == "insufficient"

    def test_enough_agreeing_commits_meet_the_floor(self) -> None:
        rows = [self._row(f"c{n}") for n in range(STALE_GRAPH_MIN_COMMITS)]
        ev = evaluate_stale_graph(rows)
        assert ev.verdict == "met"
        assert "MET" in ev.summary()

    def test_a_compared_row_without_a_commit_is_not_a_commit(self) -> None:
        row = self._row("")
        ev = evaluate_stale_graph([row])
        assert (ev.compared, ev.commits) == (1, 0)


class TestRunRecords:
    def test_a_record_holds_the_run_as_it_was(self, tmp_path) -> None:
        log = tmp_path / "runs.jsonl"
        append_run_record(
            log, at="now", kind="explicit", head="abc", base="000",
            changed_files=["b.py", "a.py"], snapshot="d1g",
            ran_files={"t/test_b.py", "t/test_a.py"}, tests_ran=7,
            failed={"t/test_b.py::test_y", "t/test_a.py::test_x"}, exit_code=1,
        )
        (row,) = load_observations(log)
        assert row == {
            "at": "now", "kind": "explicit", "head": "abc", "base": "000",
            "changed_files": ["a.py", "b.py"], "snapshot": "d1g",
            "ran_files": ["t/test_a.py", "t/test_b.py"], "tests_ran": 7,
            "failed": ["t/test_a.py::test_x", "t/test_b.py::test_y"], "exit": 1,
            "by_statement": None, "branch": None, "wall_s": None, "tests_s": None,
            "state": None, "differing": None, "environment": None, "outcome": None,
            "root": None, "kept": None, "skipped": None, "order": None,
        }
        # The by-statement selector's facts are stored as given; not asking
        # (above) is null, which is not "it would have selected nothing".
        append_run_record(
            log, at="now", kind="explicit", head="abc", base="000", changed_files=[],
            snapshot=None, ran_files=None, tests_ran=None, failed=None, exit_code=0,
            by_statement={"tests": 0, "failed_not_selected": []})
        assert load_observations(log)[1]["by_statement"] == {
            "tests": 0, "failed_not_selected": []}

    def test_a_record_holds_the_state_the_environment_and_the_outcome(self, tmp_path) -> None:
        log = tmp_path / "runs.jsonl"
        append_run_record(
            log, at="now", kind="selected", head="abc", base="000", changed_files=[],
            snapshot="d1g", ran_files=[], tests_ran=0, failed=[], exit_code=0,
            state="s1", differing={"b.py": None, "a.py": "100644 x"}, environment="e1",
            outcome={"complete": True, "stopped": None})
        (row,) = load_observations(log)
        assert row["state"] == "s1" and row["environment"] == "e1"
        assert row["differing"] == {"a.py": "100644 x", "b.py": None}
        assert list(row["differing"]) == ["a.py", "b.py"], "stored in one order"
        assert row["outcome"] == {"complete": True, "stopped": None}

    def test_a_record_holds_its_checkout_and_what_it_kept_and_skipped(self, tmp_path) -> None:
        log = tmp_path / "runs.jsonl"
        append_run_record(
            log, at="now", kind="selected", head="abc", base="000", changed_files=[],
            snapshot=None, ran_files=[], tests_ran=0, failed=[], exit_code=0,
            root="/r", kept="k1", skipped={"files": ["t/test_a.py"], "state": "s0", "at": "then"})
        (row,) = load_observations(log)
        assert (row["root"], row["kept"]) == ("/r", "k1")
        assert row["skipped"] == {"files": ["t/test_a.py"], "state": "s0", "at": "then"}

    def test_no_junit_is_null_not_nothing_failed(self, tmp_path) -> None:
        log = tmp_path / "runs.jsonl"
        append_run_record(log, at="now", kind="selected", head="abc", base="000",
                          changed_files=[], snapshot=None, ran_files=None,
                          tests_ran=None, failed=None, exit_code=None)
        append_run_record(log, at="now", kind="selected", head="abc", base="000",
                          changed_files=[], snapshot=None, ran_files=[],
                          tests_ran=0, failed=[], exit_code=5)
        blind, looked = load_observations(log)
        assert blind["failed"] is None and blind["ran_files"] is None
        assert looked["failed"] == [] and looked["ran_files"] == []

    def test_a_record_holds_its_branch_and_how_long_it_took(self, tmp_path) -> None:
        """The cycle log (``cycle_log.py``) sums these per merged PR. Absent
        (``None``) is "not measured", which a sum must not read as 0."""
        log = tmp_path / "runs.jsonl"
        append_run_record(log, at="now", kind="selected", head="abc", base="000",
                          changed_files=[], snapshot=None, ran_files=[], tests_ran=3,
                          failed=[], exit_code=0, branch="me/feat/x", wall_s=41.0,
                          tests_s=30.0)
        (row,) = load_observations(log)
        assert (row["branch"], row["wall_s"], row["tests_s"]) == ("me/feat/x", 41.0, 30.0)

    def test_a_second_record_does_not_replace_the_first(self, tmp_path) -> None:
        log = tmp_path / "deep" / "runs.jsonl"
        for head in ("aaa", "bbb"):
            append_run_record(log, at="now", kind="full", head=head, base="000",
                              changed_files=[], snapshot=None, ran_files=[],
                              tests_ran=0, failed=[], exit_code=0)
        assert [r["head"] for r in load_observations(log)] == ["aaa", "bbb"]


class TestSnapshots:
    def test_a_snapshot_can_be_read_back_by_its_digest(self, tmp_path) -> None:
        patch = b"diff --git a/x b/x\n+new line\n"
        digest = store_snapshot(tmp_path / "snap", patch)
        assert len(digest) == 64
        with gzip.open(tmp_path / "snap" / f"{digest}.patch.gz", "rb") as fh:
            assert fh.read() == patch

    def test_the_same_change_is_stored_once(self, tmp_path) -> None:
        first = store_snapshot(tmp_path / "snap", b"same")
        stored = tmp_path / "snap" / f"{first}.patch.gz"
        stamp = stored.stat().st_mtime_ns
        assert store_snapshot(tmp_path / "snap", b"same") == first
        assert stored.stat().st_mtime_ns == stamp
        assert store_snapshot(tmp_path / "snap", b"other") != first
        assert len(list((tmp_path / "snap").iterdir())) == 2


def _run(kind: str = "explicit", *, state: str = "s1",
         failed: Optional[Sequence[str]] = (), at_risk: Optional[Sequence[str]] = (),
         left_out: Sequence[str] = (), unknown: int = 0,
         selected: int = 3, reached: int = 10,
         instead: object = ...) -> dict[str, object]:
    """A run record as ``coverage-select run-record`` writes it, reduced to
    what the bar reads. ``at_risk=None``: a row from before that field.
    ``instead``: the whole ``by_statement`` value."""
    facts: dict[str, object] = {"unknown_blocks": unknown, "failed_not_selected": list(left_out),
                                "tests": selected, "by_block": reached}
    if at_risk is not None:
        facts["failed_reaching_a_narrowed_block"] = list(at_risk)
    return {"at": "t", "kind": kind, "base": "b", "head": "h", "snapshot": state,
            "failed": None if failed is None else list(failed),
            "by_statement": facts if instead is ... else instead}


class TestStatementBar:
    """The by-statement selector's bar, set by the owner: 30 runs in which a
    failed test could have been left out, and none was."""

    def test_only_a_run_where_a_failed_test_could_have_been_left_out_counts(self) -> None:
        bar = evaluate_statement_bar([
            _run(failed=["t::a"], at_risk=["t::a"]),
            # A failed test, but it reached no function the selector narrowed.
            _run(state="s2", failed=["t::a"], at_risk=[]),
            # Green.
            _run(state="s3"),
            # The index had never seen one changed function: nothing would
            # have been narrowed on this selection.
            _run(state="s4", failed=["t::a"], at_risk=["t::a"], unknown=1),
        ])
        assert (bar.rows, bar.recorded, dict(bar.informative)) == (4, 4, {"explicit": 1})
        assert bar.misses == () and bar.verdict == "not met"

    def test_the_bar_counts_only_runs_in_which_the_selector_left_tests_out(self) -> None:
        """Where it selects every test that reached the function there is
        nothing it could have missed."""
        took_them_all = [_run(state=f"a{n}", failed=["t::a"], at_risk=["t::a"],
                              selected=10, reached=10) for n in range(STATEMENT_BAR)]
        bar = evaluate_statement_bar(took_them_all)
        assert dict(bar.informative) == {"explicit": STATEMENT_BAR} and dict(bar.left_out) == {}
        assert bar.verdict == "not met"
        text = bar.summary()
        assert f"a failed test was at risk : {STATEMENT_BAR}" in text
        assert f"AND THE SELECTOR LEFT TESTS OUT : 0 / {STATEMENT_BAR}" in text
        # The count says what it cannot see, whatever its verdict.
        assert "not seen by this count    : a failed test the index does not pair" in text
        # A row that does not say how many it selected cannot show it left any out.
        no_counts = {**_run(failed=["t::a"], at_risk=["t::a"])}
        del no_counts["by_statement"]["tests"]  # type: ignore[attr-defined]
        assert dict(evaluate_statement_bar([no_counts]).left_out) == {}
        one = evaluate_statement_bar([_run(failed=["t::a"], at_risk=["t::a"], selected=9, reached=10)])
        assert dict(one.left_out) == {"explicit": 1}

    def test_the_same_state_of_the_tree_counts_once_and_kinds_are_kept_apart(self) -> None:
        again = _run(failed=["t::a"], at_risk=["t::a"])
        bar = evaluate_statement_bar([
            again, again,
            _run(state="s2", failed=["t::a"], at_risk=["t::a"]),
            _run("selected", failed=["t::a"], at_risk=["t::a"]),
        ])
        assert dict(bar.informative) == {"explicit": 2, "selected": 1} == dict(bar.left_out)

    def test_rows_that_cannot_be_counted_say_why(self) -> None:
        bar = evaluate_statement_bar([
            _run(instead=None),
            _run(instead={"error": "KeyError: x"}),
            _run(failed=None, at_risk=["t::a"]),
            # Written before the selector recorded what it narrowed.
            _run(failed=["t::a"], at_risk=None),
        ])
        assert bar.recorded == 1 and dict(bar.informative) == {}
        assert dict(bar.uncounted) == {
            "the selector was not asked": 1, "the selector failed": 1,
            "the run left no junit report": 1,
            "written before narrowed tests were recorded": 1}

    def test_a_run_that_changed_the_selector_is_no_evidence_about_it(self) -> None:
        """Neither for it nor against it: the row was written by the code
        under change (or under a mutation control), not by the merged
        selector."""
        for file in sorted(SELECTOR_FILES):
            clean = {**_run(failed=["t::a"], at_risk=["t::a"]), "changed_files": [file, "x.py"]}
            miss = {**_run(state="s2", failed=["t::a"], at_risk=["t::a"], left_out=["t::a"]),
                    "changed_files": [file]}
            bar = evaluate_statement_bar([clean, miss])
            assert (bar.recorded, dict(bar.informative), bar.misses) == (0, {}, ()), file
            assert dict(bar.uncounted) == {"the change was to the selector itself": 2}
        elsewhere = {**_run(failed=["t::a"], at_risk=["t::a"]),
                     "changed_files": ["packages/p/src/p/other.py"]}
        assert dict(evaluate_statement_bar([elsewhere]).informative) == {"explicit": 1}

    def test_one_miss_decides_whatever_else_there_is(self) -> None:
        clean = [_run(state=f"s{n}", failed=["t::a"], at_risk=["t::a"])
                 for n in range(STATEMENT_BAR)]
        assert evaluate_statement_bar(clean[:-1]).verdict == "not met"
        met = evaluate_statement_bar(clean)
        assert met.verdict == "met" and "LEFT TESTS OUT : 30 / 30" in met.summary()
        # A miss in a row too old to be informative is still a miss.
        missed = evaluate_statement_bar(
            [*clean, _run(state="old", failed=["t::lost"], at_risk=None, left_out=["t::lost"])])
        assert missed.verdict == "missed"
        assert missed.misses == (("t", "explicit", "h", ("t::lost",)),)
        text = missed.summary()
        assert "RUNS WITH A FAILED TEST LEFT OUT : 1" in text and "t::lost" in text
        assert "verdict                   : MISSED" in text
        assert "not counted, written before narrowed tests were recorded: 1" in text
        assert "explicit: 30" in text

    def test_a_failed_test_of_a_file_the_change_edits_is_not_the_selectors(self) -> None:
        """A run of the tests reads a changed test file whole: the caller of
        the selector never deselects one of its tests, and the selector's
        record of such a test is of the test as it WAS. A test edited to
        expect another exit code, run red before the source follows, is
        neither a miss nor a run that could have shown one."""
        edited = "packages/p/tests/test_cli.py"
        row = {**_run(failed=[f"{edited}::test_exit", "t::other"],
                      at_risk=[f"{edited}::test_exit"], left_out=[f"{edited}::test_exit"]),
               "changed_files": ["packages/p/src/p/cli.py", edited]}
        bar = evaluate_statement_bar([row])
        assert bar.misses == () and dict(bar.informative) == {} and dict(bar.left_out) == {}
        assert (bar.recorded, bar.verdict) == (1, "not met")
        assert bar.edited == (1, 1)
        assert "failed tests of a changed test file, set aside : 1 in 1 run(s)" in bar.summary()

        # Another failed test left out in the same row is still a miss, and
        # the row is still evidence through it.
        both = {**row, "by_statement": {
            **row["by_statement"],  # type: ignore[dict-item]
            "failed_not_selected": [f"{edited}::test_exit", "t::other"],
            "failed_reaching_a_narrowed_block": [f"{edited}::test_exit", "t::other"]}}
        bar = evaluate_statement_bar([both])
        assert bar.misses == (("t", "explicit", "h", ("t::other",)),)
        assert dict(bar.informative) == {"explicit": 1} and bar.edited == (1, 1)

        # Set aside once per test, also when it was at risk and not left
        # out (the selector happened to select it): still no evidence.
        held = {**row, "by_statement": {
            **row["by_statement"],  # type: ignore[dict-item]
            "failed_not_selected": [],
            "failed_reaching_a_narrowed_block": [f"{edited}::test_exit", f"{edited}::test_b"]}}
        bar = evaluate_statement_bar([held, row])
        assert bar.misses == () and dict(bar.informative) == {} and bar.edited == (3, 2)

        # The file must be one the change names: a test file that merely
        # shares a directory, or a row that names no changed files, sets
        # nothing aside.
        for changed in (["packages/p/tests/test_other.py"], None):
            elsewhere = {**row, "changed_files": changed}
            bar = evaluate_statement_bar([elsewhere])
            assert len(bar.misses) == 1 and bar.edited == (0, 0), changed
            assert "set aside" not in bar.summary()


#: The run-outcome plugin's file for a run that went to its end.
_WHOLE_RUN = {"to_run": 5, "not_reported": [], "deselected": [], "stopped": None,
              "crashed_workers": 0, "exitstatus": 0}


#: The order a run's targets were handed over in, and the rule that fronted some.
_ORDER = ("t/test_e.py", "t/test_d.py", "t/test_c.py", "t/test_a.py", "t/test_b.py")
_FRONT = {"t/test_e.py": "changed_test", "t/test_d.py": "reads_changed",
          "t/test_c.py": "reads_changed", "t/test_gone.py": "reads_changed"}


class TestOrderFacts:
    """Where a run's failures stood in the order pytest was handed."""

    def test_a_failure_has_its_position_and_the_rule_that_put_it_there(self) -> None:
        facts = order_facts(_ORDER, _FRONT,
                            ["t/test_c.py::test_x[1]", "t/test_c.py::test_x[0]",
                             "t/test_b.py::TestK::test_y"])
        assert facts == {
            "targets": 5,
            "front": {"changed_test": 1, "reads_changed": 2},
            "failed_at": {"t/test_b.py": [4, None], "t/test_c.py": [2, "reads_changed"]},
        }, "a fronted file that did not run is not counted in its group"

    def test_a_green_run_still_says_how_it_was_ordered(self) -> None:
        assert order_facts(_ORDER, _FRONT, []) == {
            "targets": 5, "front": {"changed_test": 1, "reads_changed": 2}, "failed_at": {}}

    def test_a_failure_in_a_file_not_handed_over_by_name_has_no_position(self) -> None:
        """A directory or a node id was the target: the file's place is not known."""
        facts = order_facts(["packages/p/tests", "t/test_a.py::test_one"], {},
                            ["packages/p/tests/test_z.py::test_z", "t/test_a.py::test_one"])
        assert facts == {"targets": 2, "front": {}, "failed_at": {}}

    def test_a_target_given_twice_counts_once_at_its_first_place(self) -> None:
        facts = order_facts(["t/a.py", "t/b.py", "t/a.py"], {}, ["t/a.py::test_x"])
        assert facts["targets"] == 2 and facts["failed_at"] == {"t/a.py": [0, None]}

    def test_no_order_or_no_look_at_the_failures_is_not_known(self) -> None:
        assert order_facts([], _FRONT, []) is None
        assert order_facts(_ORDER, _FRONT, None) is None


class TestOutcomeFacts:
    """What the record keeps of the run-outcome plugin's file."""

    def test_no_file_is_not_known(self) -> None:
        assert outcome_facts(None) is None

    def test_a_whole_run_is_complete(self) -> None:
        assert outcome_facts(_WHOLE_RUN) == {
            "complete": True, "stopped": None, "crashed_workers": 0, "to_run": 5,
            "not_reported_files": [], "deselected_files": [],
            "failed_after_s": None, "first_failure_s": None, "session_s": None,
        }

    def test_failures_are_timed_by_file_from_the_first_of_each(self) -> None:
        facts = outcome_facts({**_WHOLE_RUN, "session_s": 90.5, "failed_after_s": {
            "t/test_b.py::test_y[1]": 40.0, "t/test_b.py::test_y[0]": 12.5,
            "t/test_a.py::TestK::test_x": 31.0}})
        assert facts["failed_after_s"] == {"t/test_a.py": 31.0, "t/test_b.py": 12.5}
        assert facts["first_failure_s"] == 12.5 and facts["session_s"] == 90.5

    def test_a_file_that_was_not_collected_is_timed_under_its_own_path(self) -> None:
        facts = outcome_facts({**_WHOLE_RUN, "failed_after_s": {"t/test_broken.py": 4.0}})
        assert facts["failed_after_s"] == {"t/test_broken.py": 4.0}

    def test_a_value_that_is_no_number_is_left_out_and_nothing_is_raised(self) -> None:
        """A raise here would lose the whole record: its caller exits 0 on
        any error and writes nothing."""
        facts = outcome_facts({**_WHOLE_RUN, "session_s": "long", "failed_after_s": {
            "t/test_a.py::test_x": None, "t/test_b.py::test_y": "7", "t/test_c.py::test_z": True,
            "t/test_d.py::test_w": 3}})
        assert facts["failed_after_s"] == {"t/test_d.py": 3.0}
        assert facts["first_failure_s"] == 3.0 and facts["session_s"] is None
        assert outcome_facts({**_WHOLE_RUN, "failed_after_s": ["x"]})["failed_after_s"] is None

    def test_a_timed_run_with_no_failure_says_none_failed(self) -> None:
        """An empty timing is a measurement; a missing one (the plugin's file
        predates it) is not."""
        facts = outcome_facts({**_WHOLE_RUN, "failed_after_s": {}, "session_s": 3.0})
        assert facts["failed_after_s"] == {} and facts["first_failure_s"] is None
        assert outcome_facts(_WHOLE_RUN)["failed_after_s"] is None

    def test_a_red_run_that_went_to_the_end_is_complete(self) -> None:
        """Complete is about what ran, not about what passed."""
        assert outcome_facts({**_WHOLE_RUN, "exitstatus": 1})["complete"] is True

    def test_a_stopped_run_is_not_complete_and_names_the_files_cut_off(self) -> None:
        facts = outcome_facts({
            **_WHOLE_RUN, "stopped": "fail-grace: stopped 15s after the first failure",
            "not_reported": ["t/test_b.py::test_y[1]", "t/test_b.py::test_y[0]",
                             "t/test_a.py::TestK::test_x"],
        })
        assert facts["complete"] is False
        assert facts["stopped"].startswith("fail-grace")
        assert facts["not_reported_files"] == ["t/test_a.py", "t/test_b.py"]

    def test_a_stop_that_cut_nothing_off_is_still_a_stop(self) -> None:
        """Told to stop as its last test finished: the reason is kept, and the
        run is not called complete on the strength of an empty list alone."""
        facts = outcome_facts({**_WHOLE_RUN, "stopped": "stopping after 1 failures"})
        assert facts["complete"] is False and facts["not_reported_files"] == []

    def test_tests_that_never_reported_make_it_incomplete_without_a_stop(self) -> None:
        facts = outcome_facts({**_WHOLE_RUN, "not_reported": ["t/test_a.py::test_x"]})
        assert facts["complete"] is False and facts["stopped"] is None

    def test_a_dead_worker_makes_it_incomplete(self) -> None:
        facts = outcome_facts({**_WHOLE_RUN, "crashed_workers": 1})
        assert facts["complete"] is False and facts["crashed_workers"] == 1

    def test_a_collection_that_never_finished_is_not_complete(self) -> None:
        facts = outcome_facts({**_WHOLE_RUN, "to_run": None, "not_reported": None})
        assert facts["complete"] is False
        assert facts["not_reported_files"] is None, "not known, which is not none"
        assert facts["to_run"] is None

    def test_a_deselection_is_named_and_does_not_make_the_run_incomplete(self) -> None:
        facts = outcome_facts({
            **_WHOLE_RUN, "deselected": ["t/test_a.py::test_x", "t/test_a.py::test_z"]})
        assert facts["complete"] is True
        assert facts["deselected_files"] == ["t/test_a.py"]

    def test_a_file_from_an_older_plugin_reads_as_little_as_it_says(self) -> None:
        """Keys missing: nothing is invented for them."""
        assert outcome_facts({}) == {
            "complete": False, "stopped": None, "crashed_workers": 0, "to_run": None,
            "not_reported_files": None, "deselected_files": [],
            "failed_after_s": None, "first_failure_s": None, "session_s": None,
        }


class TestKeptCoverage:
    """The coverage part a record keeps, stored beside the snapshots."""

    def test_it_is_stored_under_its_own_digest_and_read_back(self, tmp_path) -> None:
        data = {"by_test": {"s.py": {"t.py": [[1, 3]]}}, "at_import": {"s.py": [[1, 1]]}}
        digest = store_kept(tmp_path / "runs.d", data)
        assert len(digest) == 64
        assert (tmp_path / "runs.d" / f"{digest}.kept.json.gz").exists()
        assert load_kept(tmp_path / "runs.d", digest) == data
        assert store_kept(tmp_path / "runs.d", dict(reversed(data.items()))) == digest, (
            "the same content is one file, whatever the key order")

    def test_a_missing_or_broken_file_is_nothing_kept(self, tmp_path) -> None:
        store = tmp_path / "runs.d"
        assert load_kept(store, "0" * 64) is None
        store.mkdir()
        (store / ("1" * 64 + ".kept.json.gz")).write_bytes(b"not gzip")
        assert load_kept(store, "1" * 64) is None
        import gzip

        with gzip.open(store / ("2" * 64 + ".kept.json.gz"), "wb") as fh:
            fh.write(b"[1, 2]")
        assert load_kept(store, "2" * 64) is None, "a list is not what was stored"
        with gzip.open(store / ("3" * 64 + ".kept.json.gz"), "wb") as fh:
            fh.write(b"{not json")
        assert load_kept(store, "3" * 64) is None
