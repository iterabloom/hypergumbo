# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two recorders of ``scripts/smart-test``, executed.

WHAT THEY ARE FOR. Neither changes which tests run. Each appends to a log
that a later decision will be judged on, so the failure to guard against is a
log that fills with rows meaning something other than what they say.

THE STALE-GRAPH SHADOW runs after a FRESH slice and stores what the fresh
walk named beside what the graphs stored before it would have selected
(``coverage-select stale-record``, which also keeps the fresh graph as rows).
What is pinned:

    the comparison is the stored graph's own    it is the selection smart-test
    selection, made by the helper               acts on when it does not analyse
    the fresh graph is the ONE new survey       zero (a cache hit) or two (a
                                                second analysis) is no comparison,
                                                and the row says which
    no stored graph, or a refused one, is said  a missing comparison is stored
                                                as missing, never as agreement
    a dead helper changes nothing               it rides on every selection
    it does not run when the stored graph       there is no fresh answer to
    answered                                    compare with

THE RUN RECORD stores, for every run that reaches pytest, the commit, the
change, the test files that ran and the tests that failed
(``coverage-select run-record``). What is pinned:

    explicit-path runs are recorded             they are most runs while a change
                                                is being written
    the kind says how the tests were chosen     a replay must not read a hand-picked
                                                run as a selection
    the uncommitted change is stored            a tree that was never committed
                                                cannot be read back later
    tracker ops and stray files are left out    they are no part of the change

BOTH ARE OFF in CI, in a smart-test started by a test, and in target mode, and
each has its own switch.

The bash blocks are lifted verbatim out of ``scripts/smart-test`` and run
against stub helpers, as in ``test_smart_test_import_union.py``; the helper's
own subcommands are run for real against a small git repository.
"""
from __future__ import annotations

import gzip
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SMART_TEST = _REPO / "scripts" / "smart-test"
_HELPER = _REPO / "scripts" / "coverage-select"
_TEXT = _SMART_TEST.read_text(encoding="utf-8")
_LINES = _TEXT.splitlines()


def _function(name: str) -> str:
    start = next(i for i, ln in enumerate(_LINES) if ln == f"{name}() {{")
    end = next(i for i in range(start + 1, len(_LINES)) if _LINES[i] == "}")
    return "\n".join(_LINES[start:end + 1])


def _bash(script: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script], capture_output=True,  # noqa: S607
                          text=True, cwd=str(cwd), env=env)


# ── the stale-graph shadow ───────────────────────────────────────────────────

# The stubs log their arguments joined by "|", so a test can see where one
# argument ends: a sentence passed as one argument stays one field.
_STUB_HELPER = """#!/usr/bin/env bash
( IFS='|'; printf '%s\\n' "$*" ) >> "{calls}"
exit {rc}
"""


def _survey(cache: Path, state: str) -> Path:
    path = cache / "hypergumbo" / "fp" / "results" / state / "build" / "survey.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    return path


def _shadow(tmp_path: Path, *, new_surveys: int = 1, helper_rc: int = 0) -> tuple[list[str], int]:
    """Run the real ``stale_graph_shadow`` once. Returns (helper calls, exit
    status of the function called the way smart-test calls it)."""
    cache = tmp_path / "cache"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    helper_calls = tmp_path / "helper.calls"
    (scripts / "coverage-select").write_text(_STUB_HELPER.format(calls=helper_calls, rc=helper_rc))
    (scripts / "coverage-select").chmod(0o755)
    stale_before = _survey(cache, "before-the-slice")
    script = "\n".join([
        "set -euo pipefail",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        f'export XDG_CACHE_HOME="{cache}"',
        'CHANGED_FILES="packages/p/src/p/a.py\npackages/p/tests/test_new.py"',
        f'SLICE_OUTPUT="{tmp_path}/fresh.out"',
        'echo "packages/p/tests/test_fresh.py" > "$SLICE_OUTPUT"',
        "SLICE_DURATION_S=321",
        f'STALE_MARK="{tmp_path}/mark"',
        # Everything already in the cache is older than the mark.
        f'touch -d "1 hour ago" "{stale_before}"',
        'touch -d "30 minutes ago" "$STALE_MARK"',
        *[f'mkdir -p "{cache}/hypergumbo/fp/results/new{n}/build" && '
          f'echo "{{}}" > "{cache}/hypergumbo/fp/results/new{n}/build/survey.json"'
          for n in range(new_surveys)],
        _function("stale_graph_shadow"),
        "stale_graph_shadow || true",
        'echo "REACHED_THE_END"',
    ])
    done = _bash(script, tmp_path)
    assert "REACHED_THE_END" in done.stdout, done.stderr
    calls = helper_calls.read_text().splitlines() if helper_calls.exists() else []
    return calls, done.returncode


def test_the_fresh_answer_and_its_survey_go_to_the_helper_which_compares(tmp_path) -> None:
    helper, _ = _shadow(tmp_path)
    fresh = tmp_path / "cache/hypergumbo/fp/results/new0/build/survey.json"
    assert len(helper) == 1, "one call: the helper makes the stored graph's selection itself"
    record = helper[0]
    assert record.startswith(f"--repo-root|{tmp_path}|stale-record|--changed-files|")
    assert f"|--fresh-out|{tmp_path}/fresh.out|" in record
    assert "|--fresh-seconds|321|" in record
    assert record.endswith(f"|--fresh-survey|{fresh}")
    assert "--why" not in record


def test_a_cache_hit_is_no_comparison_and_says_so(tmp_path) -> None:
    """No survey written since the mark: the slice answered from a cached one,
    and which cached one is not known. The survey that was already in the cache
    must not be taken for the fresh graph."""
    helper, _ = _shadow(tmp_path, new_surveys=0)
    (record,) = helper
    assert record.endswith("|--why|the fresh slice left 0 new surveys in the cache; exactly 1 "
                           "identifies its graph (0: it answered from a cached survey)"), (
        "the reason is one argument, whole")
    assert "--fresh-survey" not in record


def test_two_new_surveys_cannot_be_told_apart(tmp_path) -> None:
    helper, _ = _shadow(tmp_path, new_surveys=2)
    (record,) = helper
    assert "|--why|the fresh slice left 2 new surveys in the cache" in record
    assert "--fresh-survey" not in record


def test_a_dead_helper_does_not_fail_the_selection(tmp_path) -> None:
    _, rc = _shadow(tmp_path, helper_rc=3)
    assert rc == 0


def test_the_shadow_runs_after_a_fresh_slice_only_and_before_the_tests_are_read() -> None:
    """Its place in the selection: only with a seed, only when the slice ran
    (not when the stored graph answered), only after the slice-failure exit,
    and with the mark made before the slice started."""
    mark = _TEXT.index("STALE_MARK=$(mktemp)")
    slice_run = _TEXT.index('$STABLE_HG slice --files "$CHANGED_FILE_LIST" ${SLICE_MINIMAL')
    failure = _TEXT.index('run_full_suite "slice command failed" "$CHANGED_FILES"')
    call = _TEXT.index('if [[ "$STALE_SHADOW" == "true" ]] && [[ "$GRAPH_ANSWERED" != "true" ]] '
                       '&& [[ -s "$CHANGED_FILE_LIST" ]]; then\n    stale_graph_shadow || true')
    read = _TEXT.index("AFFECTED_TESTS=$(grep -E 'packages/.*/tests/")
    assert mark < slice_run < failure < call < read


# ── the stored-graph selection ───────────────────────────────────────────────

# graph-select: logs its arguments and keeps a copy of the change list it was
# handed. Whatever its exit code it writes an answer where --output points and
# prints its line: a helper that got that far and THEN failed is the case the
# exit code exists for.
_STUB_SELECT = """#!/usr/bin/env bash
( IFS='|'; printf '%s\\n' "$*" ) >> "{calls}"
prev=""
for a in "$@"; do
    if [ "$prev" = --output ]; then echo "packages/p/tests/test_stored.py" > "$a"; fi
    if [ "$prev" = --changed-files ]; then cat "$a" > "{calls}.changed"; fi
    prev="$a"
done
[ -n "{line}" ] && echo "{line}"
[ "{rc}" = 0 ] || echo "[coverage-select] graph-select: {reason}" >&2
exit {rc}
"""

# The installed hypergumbo: a script whose first line names its interpreter.
# The interpreter here is a stand-in that prints a build name for any -c.
_STUB_INTERPRETER = """#!/usr/bin/env bash
echo "interpreter:${{PYTHONPATH-unset}}" >> "{seen}"
echo "{build}"
"""

_STUB_SLICE = """#!{interpreter}
"""


def _selection(tmp_path: Path, *, use: str = "true", select_rc: int = 0,
               build: str = "0123456789abcdef", source_changed: bool = True,
               line: str = "stored graph 3 of abc123def, 2 commit(s) old: 1 seed file(s)",
               ) -> dict[str, object]:
    """Run smart-test's own lines from the stored-graph selection to the end of
    the slice, with stand-ins for the helper and the installed hypergumbo."""
    scripts = tmp_path / "scripts"
    scripts.mkdir(parents=True)
    calls, slices = tmp_path / "select.calls", tmp_path / "slice.calls"
    (scripts / "coverage-select").write_text(_STUB_SELECT.format(
        calls=calls, rc=select_rc, line=line, reason="an added file needs a fresh analysis"))
    (scripts / "coverage-select").chmod(0o755)
    interpreter = tmp_path / "python"
    seen = tmp_path / "pythonpath.seen"
    interpreter.write_text(_STUB_INTERPRETER.format(build=build, seen=seen))
    interpreter.chmod(0o755)
    # As the command it is "run" by bash below (a function shadows it), so only
    # its first line is read: the interpreter the build name is asked from.
    hg = tmp_path / "hg"
    hg.write_text(_STUB_SLICE.format(interpreter=interpreter))
    hg.chmod(0o755)
    start = next(i for i, ln in enumerate(_LINES) if ln == "# === STORED-GRAPH SELECTION ===")
    end = next(i for i in range(start, len(_LINES))
               if _LINES[i] == "SLICE_DURATION_S=$((SECONDS - SLICE_START_S))")
    script = "\n".join([
        "set -euo pipefail",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        f'USE_STORED_GRAPH={use}',
        f'STABLE_HG="{hg}"',
        # The slice itself: recorded, and it writes a fresh answer.
        f'run_slice() {{ echo "$*" >> "{slices}"; echo "slice:${{PYTHONPATH-unset}}" >> "{seen}"; '
        'echo "packages/p/tests/test_fresh.py" > "$SLICE_OUTPUT"; }',
        # As a run in a git worktree has it: pinned to the worktree's sources.
        'export PYTHONPATH="/a/worktree/packages/x/src"',
        'CHANGED_FILES="packages/p/src/p/a.py\ndocs/notes.md"',
        f'CHANGED_FILE_LIST="{tmp_path}/changed.txt"',
        ('echo "packages/p/src/p/a.py" > "$CHANGED_FILE_LIST"' if source_changed
         else ': > "$CHANGED_FILE_LIST"'),
        f'SLICE_OUTPUT="{tmp_path}/slice.out"', f'SLICE_STDERR="{tmp_path}/slice.err"',
        ': > "$SLICE_OUTPUT"', "SLICE_MINIMAL=()", "SLICE_START_S=$SECONDS",
        _function("stable_analyzer_build"),
        *[ln.replace('$STABLE_HG slice --files "$CHANGED_FILE_LIST"',
                     'run_slice --files "$CHANGED_FILE_LIST"') for ln in _LINES[start:end + 1]],
        'echo "ANSWERED=$GRAPH_ANSWERED"', 'echo "LINE=$GRAPH_LINE"',
        'echo "OUTPUT=$(tr "\n" " " < "$SLICE_OUTPUT")"',
    ])
    done = _bash(script, tmp_path)
    assert done.returncode == 0, done.stderr
    said = dict(ln.split("=", 1) for ln in done.stdout.splitlines() if "=" in ln)
    return {
        "answered": said["ANSWERED"], "line": said["LINE"], "output": said["OUTPUT"].split(),
        "select": calls.read_text().splitlines() if calls.exists() else [],
        "seeded": (Path(f"{calls}.changed").read_text().splitlines()
                   if Path(f"{calls}.changed").exists() else None),
        "sliced": slices.exists(), "stderr": done.stderr,
        "pythonpath": seen.read_text().splitlines() if seen.exists() else [],
    }


def test_the_stored_graph_answers_and_the_repository_is_not_analysed(tmp_path) -> None:
    ran = _selection(tmp_path)
    assert ran["answered"] == "true" and not ran["sliced"]
    assert ran["output"] == ["packages/p/tests/test_stored.py"]
    assert ran["line"] == "stored graph 3 of abc123def, 2 commit(s) old: 1 seed file(s)"
    (call,) = ran["select"]
    assert call.startswith(f"--repo-root|{tmp_path}|graph-select|--changed-files|")
    assert call.endswith(f"|--output|{tmp_path}/slice.out|--build|0123456789abcdef"), (
        "only from the installed analyzer's build")
    assert ran["seeded"] == ["packages/p/src/p/a.py", "docs/notes.md"], (
        "every changed file, not the package source the slice is limited to")
    assert "selecting from stored graph 3 of abc123def" in ran["stderr"]


@pytest.mark.parametrize("refusal", [3, 4, 5, 6])
def test_a_refused_stored_graph_is_a_fresh_analysis_and_never_an_empty_selection(
        tmp_path, refusal: int) -> None:
    ran = _selection(tmp_path, select_rc=refusal)
    assert ran["answered"] == "false" and ran["sliced"]
    assert ran["output"] == ["packages/p/tests/test_fresh.py"]
    assert ran["line"] == "", "a manifest must not name a graph that did not answer"
    assert (f"stored graph not used (graph-select exit {refusal}): [coverage-select] "
            "graph-select: an added file needs a fresh analysis; analysing") in ran["stderr"]


def test_the_installed_hypergumbo_never_inherits_the_runs_pythonpath(tmp_path) -> None:
    """A worktree run pins PYTHONPATH to its own sources. Handed on, it makes
    the installed hypergumbo import the code under test: the build name is then
    another build's, no stored graph matches, and the "stable" slice is not."""
    answered = _selection(tmp_path / "answered")
    assert answered["pythonpath"] == ["interpreter:"], "the build name was asked with it set"
    refused = _selection(tmp_path / "refused", select_rc=3)
    assert refused["pythonpath"] == ["interpreter:", "slice:"], "the slice ran with it set"
    # The probe for --minimal is the third call of the installed command.
    assert "if PYTHONPATH= $STABLE_HG slice --help 2>/dev/null | grep -q -- '--minimal'; then" in _TEXT


def test_an_answer_with_no_line_about_its_graph_is_not_taken(tmp_path) -> None:
    """Exit 0 and nothing on stdout is not what graph-select does: a stand-in
    or a broken helper. The slice runs."""
    ran = _selection(tmp_path, line="")
    assert ran["answered"] == "false" and ran["sliced"]
    assert ran["output"] == ["packages/p/tests/test_fresh.py"]


def test_fresh_graph_analyses_and_asks_no_stored_graph(tmp_path) -> None:
    off = _selection(tmp_path, use="false")
    assert off["answered"] == "false" and off["sliced"] and off["select"] == []


def test_a_build_name_that_is_not_one_means_no_stored_graph(tmp_path) -> None:
    ran = _selection(tmp_path, build="Traceback (most recent call last)")
    assert ran["answered"] == "false" and ran["sliced"] and ran["select"] == []
    assert "analyzer build could not be read" in ran["stderr"]


def test_no_changed_source_asks_no_graph_and_runs_no_slice(tmp_path) -> None:
    ran = _selection(tmp_path, source_changed=False)
    assert ran["answered"] == "false" and not ran["sliced"] and ran["select"] == []
    assert ran["output"] == []


def test_the_manifest_header_names_the_graph_that_answered() -> None:
    header = _TEXT.index('echo "# Selected tests: $MANIFEST_TEST_COUNT"')
    graph = _TEXT.index('if [[ -n "${GRAPH_LINE:-}" ]]; then\n        echo "# Graph: $GRAPH_LINE"')
    assert header < graph < _TEXT.index("# === SELECTED_TESTS ===", header)


# ── the switches ─────────────────────────────────────────────────────────────

def _switches(**env: str) -> dict[str, str]:
    remember = next(ln for ln in _LINES if ln.startswith("STARTED_UNDER_SMART_TEST="))
    export_at = _LINES.index("export SMART_TEST_ACTIVE=1")
    assert _LINES.index(remember) < export_at, (
        "the inherited value must be read before smart-test sets its own, or "
        "every run looks like one started by a test and nothing is ever recorded")
    start = next(i for i, ln in enumerate(_LINES)
                 if ln.startswith('if [[ -n "${CI:-}" ]] || [[ -n "$STARTED_UNDER_SMART_TEST" ]]'))
    end = next(i for i in range(start, len(_LINES)) if _LINES[i] == "fi")
    script = "\n".join([
        "set -euo pipefail", remember, "export SMART_TEST_ACTIVE=1",
        'TARGET_MODE="${TARGET_MODE:-false}"',
        "STALE_SHADOW=true", "RUN_RECORDS=true", "USE_STORED_GRAPH=true",
        *_LINES[start:end + 1],
        'echo "$STALE_SHADOW $RUN_RECORDS $USE_STORED_GRAPH"',
    ])
    base = {"PATH": "/usr/bin:/bin"}
    done = _bash(script, _REPO, env={**base, **env})
    assert done.returncode == 0, done.stderr
    stale, runs, graph = done.stdout.split()
    return {"stale": stale, "runs": runs, "graph": graph}


def test_a_developers_run_records_and_selects_from_the_stored_graph() -> None:
    assert _switches() == {"stale": "true", "runs": "true", "graph": "true"}


@pytest.mark.parametrize("env", [
    {"CI": "true"}, {"SMART_TEST_ACTIVE": "1"}, {"TARGET_MODE": "true"},
])
def test_ci_a_nested_run_and_target_mode_record_nothing_and_use_no_stored_graph(env) -> None:
    """The stored graphs are one developer's, of this repository: a run started
    by a test, or against another repository, must not select from them."""
    assert _switches(**env) == {"stale": "false", "runs": "false", "graph": "false"}


def test_each_recorder_has_its_own_off_switch() -> None:
    assert re.search(r"^\s*--no-stale-shadow\) STALE_SHADOW=false ;;$", _TEXT, re.MULTILINE)
    assert re.search(r"^\s*--no-run-record\) RUN_RECORDS=false ;;$", _TEXT, re.MULTILINE)
    assert _TEXT.index("STALE_SHADOW=true") < _TEXT.index("--no-stale-shadow) STALE_SHADOW=false")
    assert _TEXT.index("RUN_RECORDS=true") < _TEXT.index("--no-run-record) RUN_RECORDS=false")
    assert re.search(r"^\s*--fresh-graph\) USE_STORED_GRAPH=false ;;$", _TEXT, re.MULTILINE)
    assert _TEXT.index("USE_STORED_GRAPH=true") < _TEXT.index("--fresh-graph) USE_STORED_GRAPH=false")


# ── the run record, as run_pytest makes it ───────────────────────────────────

def _run_record_block() -> str:
    start = next(i for i, ln in enumerate(_LINES)
                 if ln.strip() == 'if [[ "${RUN_RECORDS:-false}" == "true" ]]; then')
    end = next(i for i in range(start + 1, len(_LINES)) if _LINES[i] == "        fi")
    return "\n".join(_LINES[start:end + 1])


def _record_run(tmp_path: Path, *, setup: list[str], targets: str = "t/test_a.py",
                helper_rc: int = 0) -> list[str]:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    calls = tmp_path / "helper.calls"
    (scripts / "coverage-select").write_text(
        _STUB_HELPER.format(calls=calls, root=tmp_path, rc=helper_rc))
    (scripts / "coverage-select").chmod(0o755)
    script = "\n".join([
        "set -euo pipefail",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        'JUNIT_XML=".ci/pytest-results.xml"',
        *setup,
        "record() {", f'local test_targets="{targets}" exit_code=1', _run_record_block(), "}",
        "record",
        'echo "REACHED_THE_END"',
    ])
    done = _bash(script, tmp_path)
    assert "REACHED_THE_END" in done.stdout, done.stderr
    return calls.read_text().splitlines() if calls.exists() else []


def test_an_explicit_run_is_recorded_as_one(tmp_path) -> None:
    (call,) = _record_run(tmp_path, setup=["RUN_RECORDS=true", "HAS_EXPLICIT_TESTS=true"])
    assert re.fullmatch(
        re.escape(f"--repo-root|{tmp_path}|--junit|.ci/pytest-results.xml|run-record|"
                  "--kind|explicit|--exit|1|--base-branch|origin/dev|") + r"--wall-s\|\d+\|"
        r"--tests-s\|\d+"
        + re.escape(f"|--order|{tmp_path}/.ci/run-order.txt"
                    f"|--order-front|{tmp_path}/.ci/run-order-front.txt"), call), call


def test_the_record_is_given_the_order_the_targets_were_handed_over_in(tmp_path) -> None:
    """One target a line as pytest got them, and the rule that put each
    fronted file ahead. A node id's brackets are not expanded as a pattern."""
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "test_x1.py").write_text("")
    _record_run(tmp_path, targets="t/test_b.py t/test_a.py t/test_x[1].py", setup=[
        "RUN_RECORDS=true", "RUN_ORDER_FRONT=$'reads_changed\\tt/test_b.py'"])
    assert (tmp_path / ".ci/run-order.txt").read_text().splitlines() == [
        "t/test_b.py", "t/test_a.py", "t/test_x[1].py"]
    assert (tmp_path / ".ci/run-order-front.txt").read_text() == "reads_changed\tt/test_b.py\n"
    (tmp_path / "bare").mkdir()
    _record_run(tmp_path / "bare", setup=["RUN_RECORDS=true"])
    assert (tmp_path / "bare/.ci/run-order-front.txt").read_text().strip() == "", (
        "a run that orders nothing fronts nothing")


def test_an_explicit_run_has_no_front_even_after_a_selection_made_one(tmp_path) -> None:
    (call,) = _record_run(tmp_path, setup=[
        "RUN_RECORDS=true", "HAS_EXPLICIT_TESTS=true",
        "RUN_ORDER_FRONT=$'reads_changed\\tt/test_a.py'"])
    assert "|--order|" in call
    assert (tmp_path / ".ci/run-order-front.txt").read_text().strip() == ""


def test_a_full_run_records_no_order(tmp_path) -> None:
    """Its targets are two directories: "2 targets, no failure placed" would
    read as an ordered run. The front a selection left is not its own."""
    (call,) = _record_run(tmp_path, targets="packages/*/tests/ tests/", setup=[
        "RUN_RECORDS=true", 'FULL_SUITE_PYTEST_TARGETS="packages/*/tests/ tests/"',
        "RUN_ORDER_FRONT=$'reads_changed\\tt/test_a.py'"])
    assert "|--kind|full|" in call and "--order" not in call
    assert not (tmp_path / ".ci/run-order.txt").exists()


def test_an_order_that_cannot_be_written_does_not_fail_the_run(tmp_path) -> None:
    """The run is over and its verdict stands; the record goes without."""
    (tmp_path / ".ci" / "run-order.txt").mkdir(parents=True)
    (call,) = _record_run(tmp_path, setup=["RUN_RECORDS=true"])
    assert "|run-record|" in call and "--order" not in call


def test_the_run_record_is_given_the_runs_wall_time_and_the_tests_part(tmp_path) -> None:
    """``SECONDS`` is the run so far; ``pytest_start_s`` is where the tests
    began (set by run_pytest; absent when a test drives the block alone, and
    then the tests' part is 0, never an error under ``set -u``)."""
    (call,) = _record_run(tmp_path, setup=["RUN_RECORDS=true", "SECONDS=50",
                                           "pytest_start_s=20"])
    assert re.search(r"\|--wall-s\|5\d\|--tests-s\|3\d\|--order\|", call), call
    (tmp_path / "helper.calls").unlink()
    (tmp_path / "scripts" / "coverage-select").unlink()
    (tmp_path / "scripts").rmdir()
    (call,) = _record_run(tmp_path, setup=["RUN_RECORDS=true", "SECONDS=50"])
    assert "|--tests-s|0|--order|" in call, call


def test_a_selected_run_and_a_full_run_are_told_apart(tmp_path) -> None:
    (selected,) = _record_run(tmp_path, setup=[
        "RUN_RECORDS=true", "HAS_EXPLICIT_TESTS=false", 'FULL_SUITE_PYTEST_TARGETS="packages tests"'])
    assert "|--kind|selected|" in selected
    (tmp_path / "helper.calls").unlink()
    (tmp_path / "scripts" / "coverage-select").unlink()
    (tmp_path / "scripts").rmdir()
    (full,) = _record_run(tmp_path, targets="packages tests", setup=[
        "RUN_RECORDS=true", "HAS_EXPLICIT_TESTS=false", 'FULL_SUITE_PYTEST_TARGETS="packages tests"'])
    assert "|--kind|full|" in full


def test_the_branch_the_baseline_is_taken_from_is_passed_on(tmp_path) -> None:
    (call,) = _record_run(tmp_path, setup=["RUN_RECORDS=true", "BASE_BRANCH=origin/main"])
    assert "|--base-branch|origin/main|" in call


def test_nothing_is_recorded_when_the_switch_is_off_or_absent(tmp_path) -> None:
    """Absent is the state of every test that drives ``run_pytest`` alone."""
    assert _record_run(tmp_path, setup=[]) == []
    (tmp_path / "scripts" / "coverage-select").unlink()
    (tmp_path / "scripts").rmdir()
    assert _record_run(tmp_path, setup=["RUN_RECORDS=false"]) == []


def test_the_cycle_log_collects_after_the_record_and_cannot_fail_the_run(tmp_path) -> None:
    """``cycle_log.py``: each recorded run brings the cycle log up to date, in
    the background. A collector that fails (exit 3 here) leaves the run's
    outcome alone, and a tree without the script skips it (every other test
    in this file)."""
    cycles = tmp_path / "cycle.calls"
    stub = _STUB_HELPER.format(calls=cycles, root=tmp_path, rc=3).replace("'", "'\\''")
    (call,) = _record_run(tmp_path, setup=[
        "RUN_RECORDS=true",
        f"printf '%s' '{stub}' > \"$TOOLS_ROOT/scripts/cycle-log\"",
        'chmod +x "$TOOLS_ROOT/scripts/cycle-log"'])
    assert "|run-record|" in call
    # It runs in the background: the run has ended before it writes. The
    # stub's `>>` creates the file before it writes the line, so wait for
    # the line, not the file.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (
        cycles.exists() and cycles.read_text().endswith("\n")
    ):
        time.sleep(0.05)
    assert cycles.read_text().splitlines() == [f"--repo-root|{tmp_path}|collect|--quiet"]


def test_the_cycle_log_collector_does_not_hold_the_smart_test_lock(tmp_path) -> None:
    """smart-test holds its flock on fd 9 for its whole run. The collector
    outlives the run, so it must not inherit fd 9: it would hold the lock
    and every smart-test after this one would refuse to start."""
    seen = tmp_path / "fd9.seen"
    (call,) = _record_run(tmp_path, setup=[
        "RUN_RECORDS=true",
        'exec 9>"$TOOLS_ROOT/smart-test.lock"',
        # The test gate's runs lock, as test_gate_pass leaves it to the run.
        # Read by the file it names: bash keeps saved copies of descriptors at 10 and up.
        'exec {TEST_GATE_RUNS_FD}>"$TOOLS_ROOT/runs"', 'export SEEN_RUNS_FILE="$TOOLS_ROOT/runs"',
        f"printf '#!/usr/bin/env bash\\n"
        f"if [[ -e /proc/self/fd/9 ]]; then echo open; else echo closed; fi > {seen}.tmp\\n"
        f"if find /proc/$$/fd -lname \"$SEEN_RUNS_FILE\" | grep -q .; then echo open; else echo closed; fi >> {seen}.tmp\\n"
        f"mv {seen}.tmp {seen}\\n' "
        '> "$TOOLS_ROOT/scripts/cycle-log"',
        'chmod +x "$TOOLS_ROOT/scripts/cycle-log"'])
    assert "|run-record|" in call
    deadline = time.monotonic() + 10
    while not seen.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen.read_text().split() == ["closed", "closed"], (
        "fd 9 (the checkout lock), then the test gate's runs lock")


def test_a_dead_helper_does_not_change_the_runs_outcome(tmp_path) -> None:
    assert len(_record_run(tmp_path, setup=["RUN_RECORDS=true"], helper_rc=3)) == 1


# ── what the run starts on, as run_pytest gathers it ─────────────────────────

_BEGIN_FIRST_LINE = ('if [[ "${RUN_RECORDS:-false}" == "true" ]] '
                     '&& [[ "${RAW_OUTPUT:-false}" != "true" ]]; then')


def _run_begin_block() -> str:
    start = next(i for i, ln in enumerate(_LINES) if ln.strip() == _BEGIN_FIRST_LINE)
    end = next(i for i in range(start + 1, len(_LINES)) if _LINES[i] == "    fi")
    return "\n".join(_LINES[start:end + 1])


def _begin_run(tmp_path: Path, *, setup: list[str], helper_rc: int = 0,
               plugin: bool = True) -> tuple[list[str], str]:
    """Drive the real block. Returns (helper calls, what the block left in
    ``run_begin | run_outcome | extra_args``)."""
    scripts = tmp_path / "scripts"
    (scripts / "pytest_plugins").mkdir(parents=True)
    (tmp_path / ".ci").mkdir()
    for stale in ("run-begin.json", "run-outcome.json"):
        (tmp_path / ".ci" / stale).write_text("left by an earlier run")
    if plugin:
        (scripts / "pytest_plugins" / "pytest_run_outcome.py").write_text("")
    calls = tmp_path / "helper.calls"
    (scripts / "coverage-select").write_text(
        _STUB_HELPER.format(calls=calls, root=tmp_path, rc=helper_rc))
    (scripts / "coverage-select").chmod(0o755)
    script = "\n".join([
        "set -euo pipefail",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        *setup,
        "begin() {",
        'local plugin_dir="$TOOLS_ROOT/scripts/pytest_plugins" extra_args=("-q")',
        'local run_begin="" run_outcome=""',
        _run_begin_block(),
        '( IFS="|"; echo "LEFT=$run_begin|$run_outcome|${extra_args[*]}" )',
        "}",
        "begin",
        f'ls "{tmp_path}/.ci"',
    ])
    done = _bash(script, tmp_path)
    assert "LEFT=" in done.stdout, done.stderr
    return (calls.read_text().splitlines() if calls.exists() else []), done.stdout


def test_a_recorded_run_reads_its_tree_before_the_tests(tmp_path) -> None:
    calls, out = _begin_run(tmp_path, setup=["RUN_RECORDS=true", "BASE_BRANCH=origin/main"])
    begin = f"{tmp_path}/.ci/run-begin.json"
    outcome = f"{tmp_path}/.ci/run-outcome.json"
    assert calls == [
        f"--repo-root|{tmp_path}|run-begin|--out|{begin}|--base-branch|origin/main"]
    assert f"LEFT={begin}|{outcome}|-p|pytest_run_outcome|--run-outcome={outcome}|-q" in out
    assert "run-begin.json" not in out.split("LEFT=")[1].split("\n", 1)[1], (
        "the earlier run's files are gone before this run's are written")
    assert "run-outcome.json" not in out.split("LEFT=")[1].split("\n", 1)[1]


def test_a_tree_the_pass_cache_just_read_is_not_read_again(tmp_path) -> None:
    """The plan and the record are of one reading (PASS_CACHE_BEGUN). The
    stub writes nothing, so the file still there afterwards is the plan's."""
    begin = f"{tmp_path}/.ci/run-begin.json"
    calls, out = _begin_run(tmp_path, setup=["RUN_RECORDS=true", f'PASS_CACHE_BEGUN="{begin}"'])
    assert calls == [], "no second reading"
    after = out.split("LEFT=")[1].split("\n", 1)[1]
    assert "run-begin.json" in after and "run-outcome.json" not in after
    assert f"LEFT={begin}|" in out


def test_a_reading_the_pass_cache_did_not_leave_is_made(tmp_path) -> None:
    """The variable names another file, or names the file and it is not there."""
    calls, _out = _begin_run(tmp_path / "other", setup=[
        "RUN_RECORDS=true", 'PASS_CACHE_BEGUN="/elsewhere/run-begin.json"'])
    assert len(calls) == 1
    root = tmp_path / "gone"
    calls, _out = _begin_run(root, setup=[
        "RUN_RECORDS=true", f'PASS_CACHE_BEGUN="{root}/.ci/run-begin.json"',
        f'rm -f "{root}/.ci/run-begin.json"'])
    assert len(calls) == 1


def test_a_run_that_leaves_no_record_gathers_nothing(tmp_path) -> None:
    """Switch off or absent (a test driving ``run_pytest`` alone), or --raw."""
    for number, setup in enumerate(([], ["RUN_RECORDS=false"],
                                    ["RUN_RECORDS=true", "RAW_OUTPUT=true"])):
        calls, out = _begin_run(tmp_path / str(number), setup=setup)
        assert calls == [] and "LEFT=||-q" in out


def test_a_dead_run_begin_does_not_stop_the_run(tmp_path) -> None:
    calls, out = _begin_run(tmp_path, setup=["RUN_RECORDS=true"], helper_rc=3)
    assert len(calls) == 1 and "pytest_run_outcome" in out


def test_without_the_plugin_no_outcome_is_asked_for(tmp_path) -> None:
    """A tree whose tools lack the plugin still records what it started on."""
    calls, out = _begin_run(tmp_path, setup=["RUN_RECORDS=true"], plugin=False)
    assert len(calls) == 1
    assert f"LEFT={tmp_path}/.ci/run-begin.json||-q" in out


def test_the_record_is_given_what_was_gathered(tmp_path) -> None:
    (call,) = _record_run(tmp_path, setup=[
        "RUN_RECORDS=true", 'run_begin="/r/.ci/run-begin.json"',
        'run_outcome="/r/.ci/run-outcome.json"'])
    assert call.endswith("|--begun|/r/.ci/run-begin.json|--outcome|/r/.ci/run-outcome.json")
    # Driven alone the two are unset, and the call says nothing of them.
    (tmp_path / "bare").mkdir()
    (bare,) = _record_run(tmp_path / "bare", setup=["RUN_RECORDS=true"])
    assert "--begun" not in bare and "--outcome" not in bare


def test_the_tree_is_read_before_pytest_runs() -> None:
    body = _function("run_pytest")
    begin = body.index(_BEGIN_FIRST_LINE)
    ran = body.index('pytest $test_targets "${COV_PATHS[@]}" --junit-xml="$JUNIT_XML"')
    assert begin < ran < body.index("run-record")


def test_the_record_is_made_inside_run_pytest_after_the_tests_ran() -> None:
    body = _function("run_pytest")
    ran = body.index('summarize_pytest_output "$PYTEST_LOG" "$exit_code" "$zero_run"')
    record = body.index('if [[ "${RUN_RECORDS:-false}" == "true" ]]; then')
    assert ran < record < body.rindex("return $exit_code")


# ── coverage-select's own subcommands, against a real repository ─────────────

def _git(repo: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
         "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *argv],
        capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _helper(repo: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    logs = repo.parent / "logs"
    return subprocess.run(
        [sys.executable, str(_HELPER), "--repo-root", str(repo),
         "--runs", str(logs / "runs.jsonl"), "--stale-log", str(logs / "stale.jsonl"),
         "--index", str(logs / "index.sqlite"), *argv],
        capture_output=True, text=True, cwd=str(repo))


def _rows(repo: Path, name: str) -> list[dict]:
    path = repo.parent / "logs" / name
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Two commits: ``base`` marks the first, the second changes ``a.py``."""
    root = tmp_path / "repo"
    (root / "packages/p/src/p").mkdir(parents=True)
    (root / "packages/p/tests").mkdir(parents=True)
    (root / ".agent/tracker/.ops").mkdir(parents=True)
    (root / "packages/p/src/p/a.py").write_text("A = 1\n")
    (root / "packages/p/src/p/b.py").write_text("B = 1\n")
    (root / "packages/p/tests/test_a.py").write_text("def test_a():\n    pass\n")
    (root / ".agent/tracker/.ops/x.ops").write_text("op 1\n")
    _git(root, "init", "-q", "-b", "work")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "one")
    _git(root, "branch", "base")
    (root / "packages/p/src/p/a.py").write_text("A = 2\n")
    _git(root, "commit", "-q", "-am", "two")
    return root


_JUNIT = """<testsuites><testsuite>
<testcase classname="packages.p.tests.test_a" name="test_a"/>
<testcase classname="packages.p.tests.test_new" name="test_new"><failure>boom</failure></testcase>
</testsuite></testsuites>
"""


def test_a_run_record_holds_the_commit_the_change_and_the_failures(repo: Path) -> None:
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    (repo / "packages/p/tests/test_new.py").write_text("def test_new():\n    assert 0\n")
    (repo / "junk.txt").write_text("not part of any change\n")
    (repo / ".agent/tracker/.ops/x.ops").write_text("op 1\nop 2\n")
    (repo / "junit.xml").write_text(_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["head"] == _git(repo, "rev-parse", "HEAD")
    assert row["base"] == _git(repo, "rev-parse", "base")
    assert row["kind"] == "explicit" and row["exit"] == 1
    assert row["changed_files"] == [
        "packages/p/src/p/a.py", "packages/p/src/p/b.py", "packages/p/tests/test_new.py"]
    assert row["ran_files"] == ["packages/p/tests/test_a.py", "packages/p/tests/test_new.py"]
    assert row["tests_ran"] == 2
    assert row["failed"] == ["packages/p/tests/test_new.py::test_new"]
    assert row["by_statement"] is None, "no index: the selector was not asked"
    with gzip.open(repo.parent / "logs" / "runs.d" / f"{row['snapshot']}.patch.gz", "rt") as fh:
        patch = fh.read()
    assert "+B = 2" in patch, "the uncommitted edit"
    assert "+    assert 0" in patch, "the untracked test file"
    assert "A = 2" not in patch, "the committed change is in the commit, not the snapshot"
    assert "junk" not in patch and "op 2" not in patch


def _timings(repo: Path, seconds: dict[str, float]) -> Path:
    store = repo.parent / "timings.json"
    store.write_text(json.dumps({
        f"{name}::test_x": {"runs": [{"seconds": s, "timestamp": "t"}]}
        for name, s in seconds.items()}))
    return store


def test_run_order_prints_the_cheapest_first_with_a_named_file_counted_cheaper(repo: Path) -> None:
    (repo / "set.txt").write_text("t/test_slow.py\nt/test_gate.py\nt/test_mid.py\nt/test_new.py\n")
    (repo / "front.txt").write_text("reads_changed\tt/test_gate.py\n")
    store = _timings(repo, {"t/test_slow.py": 100.0, "t/test_gate.py": 15.0, "t/test_mid.py": 10.0})
    done = _helper(repo, "run-order", "--run-set", str(repo / "set.txt"),
                   "--front", str(repo / "front.txt"), "--timings", str(store))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["t/test_gate.py", "t/test_mid.py", "t/test_new.py", "t/test_slow.py"], (
        "the gate as a 1.5 s file; the file never timed as the median one, 15 s")
    bare = _helper(repo, "run-order", "--run-set", str(repo / "set.txt"), "--timings", str(store))
    assert bare.stdout.split() == ["t/test_mid.py", "t/test_gate.py", "t/test_new.py", "t/test_slow.py"]


def test_run_order_says_nothing_without_a_time_for_any_file_of_the_run(repo: Path) -> None:
    """No store, one that is no object, or one about other files: the caller
    keeps the order it has."""
    (repo / "set.txt").write_text("t/test_b.py\nt/test_a.py\n")
    elsewhere = _timings(repo, {"other/test_z.py": 3.0})
    broken = repo.parent / "broken.json"
    broken.write_text("[1, 2")
    for store in (repo.parent / "absent.json", elsewhere, broken):
        done = _helper(repo, "run-order", "--run-set", str(repo / "set.txt"), "--timings", str(store))
        assert done.returncode == 0 and done.stdout == "", store


def test_a_run_record_holds_where_its_failures_stood_in_the_order(repo: Path) -> None:
    (repo / "packages/p/tests/test_new.py").write_text("def test_new():\n    assert 0\n")
    (repo / "junit.xml").write_text(_JUNIT)
    (repo / "order.txt").write_text(
        "packages/p/tests/test_gate.py\npackages/p/tests/test_new.py\npackages/p/tests/test_a.py\n")
    (repo / "front.txt").write_text(
        "reads_changed\tpackages/p/tests/test_gate.py\nreads_changed\tpackages/p/tests/test_new.py\n")
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "selected", "--exit", "1", "--base-branch", "base",
                   "--order", str(repo / "order.txt"), "--order-front", str(repo / "front.txt"))
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["order"] == {
        "targets": 3, "front": {"reads_changed": 2},
        "failed_at": {"packages/p/tests/test_new.py": [1, "reads_changed"]}}


def test_a_run_record_without_an_order_says_it_was_not_gathered(repo: Path) -> None:
    (repo / "junit.xml").write_text(_JUNIT)
    assert _helper(repo, "--junit", str(repo / "junit.xml"), "run-record", "--kind", "explicit",
                   "--exit", "1", "--base-branch", "base").returncode == 0
    assert _helper(repo, "--junit", str(repo / "junit.xml"), "run-record", "--kind", "explicit",
                   "--exit", "1", "--base-branch", "base",
                   "--order", str(repo / "absent.txt")).returncode == 0
    (repo / "order.txt").write_text("packages/p/tests/test_a.py\n")
    assert _helper(repo, "run-record", "--kind", "explicit", "--exit", "1", "--base-branch", "base",
                   "--order", str(repo / "order.txt")).returncode == 0
    no_flag, no_file, no_junit = _rows(repo, "runs.jsonl")
    assert no_flag["failed"] is not None and no_flag["order"] is None
    assert no_file["failed"] is not None and no_file["order"] is None
    assert no_junit["failed"] is None and no_junit["order"] is None, (
        "nobody looked for failures: where they stood is not known")


def test_a_run_record_holds_the_branch_and_the_durations_it_was_given(repo: Path) -> None:
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base", "--wall-s", "41", "--tests-s", "30")
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert (row["branch"], row["wall_s"], row["tests_s"]) == ("work", 41.0, 30.0)
    _git(repo, "checkout", "-q", "--detach")
    assert _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base").returncode == 0
    detached = _rows(repo, "runs.jsonl")[1]
    assert detached["branch"] is None, "a detached HEAD is on no branch"
    assert detached["wall_s"] is None and detached["tests_s"] is None, "not given: not measured"


def _begin(repo: Path) -> dict:
    out = repo.parent / "begin.json"
    done = _helper(repo, "run-begin", "--out", str(out), "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    return json.loads(out.read_text())


def test_run_begin_names_the_tree_by_content(repo: Path) -> None:
    """Every path that differs from HEAD, with what it holds: an edit, a file
    made executable, a file gone, an untracked file (also one outside the
    change surface, and tracker data), a link."""
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    (repo / "packages/p/src/p/a.py").chmod(0o755)
    (repo / "packages/p/tests/test_a.py").unlink()
    (repo / "junk.txt").write_text("outside the change surface\n")
    (repo / ".agent/tracker/.ops/x.ops").write_text("op 1\nop 2\n")
    (repo / "link").symlink_to("junk.txt")
    begun = _begin(repo)
    blob = _git(repo, "hash-object", "packages/p/src/p/b.py")
    assert begun["differing"] == {
        ".agent/tracker/.ops/x.ops": "100644 " + _git(repo, "hash-object", ".agent/tracker/.ops/x.ops"),
        "junk.txt": "100644 " + _git(repo, "hash-object", "junk.txt"),
        "link": "120000 junk.txt",
        "packages/p/src/p/a.py": "100755 " + _git(repo, "hash-object", "packages/p/src/p/a.py"),
        "packages/p/src/p/b.py": f"100644 {blob}",
        "packages/p/tests/test_a.py": None,
    }
    # Spelled as git spells a committed path, so the two can be compared.
    committed = _git(repo, "ls-tree", "HEAD", "packages/p/src/p/b.py").split()
    assert begun["differing"]["packages/p/src/p/b.py"].split()[0] == committed[0]
    assert begun["head"] == _git(repo, "rev-parse", "HEAD")
    assert begun["base"] == _git(repo, "rev-parse", "base")
    assert begun["branch"] == "work"
    assert len(begun["state"]) == 64 and len(begun["environment"]) == 64


def test_a_clean_tree_differs_in_nothing(repo: Path) -> None:
    begun = _begin(repo)
    assert begun["differing"] == {} and begun["snapshot"] is None
    assert begun["changed_files"] == ["packages/p/src/p/a.py"], "the committed change"


def test_the_state_is_the_content_whatever_the_route(repo: Path) -> None:
    """The same bytes name the same state; another byte names another."""
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    first = _begin(repo)
    (repo / "packages/p/src/p/b.py").write_text("B = 3\n")
    other = _begin(repo)
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    again = _begin(repo)
    assert first["state"] == again["state"] != other["state"]
    assert first["environment"] == other["environment"]


def test_the_record_is_of_the_tree_the_run_started_on(repo: Path) -> None:
    """An edit made while the tests ran, and the manifest the run rewrote,
    are not what the tests ran against."""
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    begun = _begin(repo)
    (repo / "packages/p/src/p/b.py").write_text("B = 99  # edited during the run\n")
    (repo / "packages/p/tests/test_late.py").write_text("def test_late():\n    pass\n")
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base", "--begun", str(repo.parent / "begin.json"))
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["state"] == begun["state"] and row["differing"] == begun["differing"]
    assert row["environment"] == begun["environment"]
    assert row["snapshot"] == begun["snapshot"]
    assert row["changed_files"] == ["packages/p/src/p/a.py", "packages/p/src/p/b.py"]
    with gzip.open(repo.parent / "logs" / "runs.d" / f"{row['snapshot']}.patch.gz", "rt") as fh:
        patch = fh.read()
    assert "+B = 2" in patch and "B = 99" not in patch and "test_late" not in patch


def test_without_a_begin_file_the_state_is_not_known(repo: Path) -> None:
    """The tree is read after the run, as before; it is not passed off as the
    tree the tests ran against. A begin file that is not there, or not JSON,
    is no begin file."""
    (repo / "packages/p/src/p/b.py").write_text("B = 2\n")
    (repo.parent / "garbage.json").write_text("not json")
    for begun in ((), ("--begun", str(repo.parent / "absent.json")),
                  ("--begun", str(repo.parent / "garbage.json"))):
        done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                       "--base-branch", "base", *begun)
        assert done.returncode == 0, done.stderr
    for row in _rows(repo, "runs.jsonl"):
        assert row["state"] is None and row["differing"] is None
        assert row["snapshot"] is not None and row["head"] == _git(repo, "rev-parse", "HEAD")
        assert len(row["environment"]) == 64, "the environment does not move during a run"
        assert row["outcome"] is None, "no outcome file: nobody looked"


def test_the_record_keeps_how_the_run_ended(repo: Path) -> None:
    outcome = repo.parent / "outcome.json"
    outcome.write_text(json.dumps({
        "to_run": 3, "not_reported": ["packages/p/tests/test_a.py::test_c"],
        "deselected": ["packages/p/tests/test_b.py::test_d"],
        "stopped": "fail-grace: stopped 15s after the first failure",
        "crashed_workers": 0, "exitstatus": 1, "session_s": 61.5,
        "failed_after_s": {"packages/p/tests/test_a.py::test_b": 44.0}}))
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "1",
                   "--base-branch", "base", "--outcome", str(outcome))
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["outcome"] == {
        "complete": False, "stopped": "fail-grace: stopped 15s after the first failure",
        "crashed_workers": 0, "to_run": 3,
        "not_reported_files": ["packages/p/tests/test_a.py"],
        "deselected_files": ["packages/p/tests/test_b.py"],
        "failed_after_s": {"packages/p/tests/test_a.py": 44.0},
        "first_failure_s": 44.0, "session_s": 61.5,
    }


def test_a_run_on_a_committed_tree_needs_no_snapshot(repo: Path) -> None:
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["snapshot"] is None
    assert row["changed_files"] == ["packages/p/src/p/a.py"]
    assert row["failed"] is None and row["ran_files"] is None and row["tests_ran"] is None, (
        "no junit report was given: that is not the same as nothing failed")
    assert not (repo.parent / "logs" / "runs.d").exists()


_CALC = """\
def f(x):
    if x < 0:
        return -1
    a = 1
    b = a + 1
    return b
"""

_CALC_JUNIT = """<testsuites><testsuite>
<testcase classname="packages.p.tests.test_calc" name="test_early"><failure>boom</failure></testcase>
<testcase classname="packages.p.tests.test_calc" name="test_full"><failure>boom</failure></testcase>
<testcase classname="packages.p.tests.test_a" name="test_a"><failure>boom</failure></testcase>
</testsuite></testsuites>
"""


def _calc_repo(repo: Path, *, index_saw: str = _CALC, block: str = "f",
               early_starts: str = "") -> Path:
    """``calc.py`` committed at ``base``; an index in which test_early ran the
    early return of ``f`` and test_full ran the rest, each with a read record
    (test_early's shows it starting ``early_starts``). Returns calc.py."""
    from hypergumbo_core import prose_only
    from hypergumbo_core import selection_index as si
    from hypergumbo_core.block_hash import blocks_for_source

    calc = repo / "packages/p/src/p/calc.py"
    calc.write_text(_CALC)
    (repo / "packages/p/tests/test_calc.py").write_text(
        "def test_early():\n    pass\n\ndef test_full():\n    pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "calc")
    # The base is this commit: calc.py's later edit is the whole change.
    _git(repo, "branch", "-f", "base", "HEAD")
    early, full = (f"{repo}/packages/p/tests/test_calc.py::{name}"
                   for name in ("test_early", "test_full"))
    key = (str(calc), block)
    conn = si.open_index(repo.parent / "logs" / "index.sqlite")
    si.store_edges(
        conn, {early: [key], full: [key]},
        digests={str(calc): {b.name: b.digest for b in blocks_for_source(str(calc), index_saw)}},
        statements={early: {key: si._int_bitmap(0b00011)}, full: {key: si._int_bitmap(0b11101)}})
    prose_only.ensure_schema(conn)
    for name, spawns in (("test_early", early_starts), ("test_full", "")):
        conn.execute(
            "INSERT INTO read_test (test_id, test_file, opaque, observed) VALUES (?, ?, ?, 1)",
            (f"packages/p/tests/test_calc.py::{name}", "packages/p/tests/test_calc.py", spawns))
    conn.commit()
    conn.close()
    return calc


def test_a_run_record_says_what_selecting_by_statement_would_have_cost(repo: Path) -> None:
    calc = _calc_repo(repo)
    calc.write_text(_CALC.replace("b = a + 1", "b = a + 2"))
    (repo / "packages/p/notes.md").write_text("a note\n")
    (repo / "junit.xml").write_text(_CALC_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    (row,) = _rows(repo, "runs.jsonl")
    assert row["by_statement"] == {
        "changed_blocks": 1, "answers": {"by statement": 1}, "import_time_blocks": 0,
        "unknown_blocks": 0,
        # test_full ran the edited line; test_early returned before it.
        "tests": 1, "by_block": 2,
        "failed_reaching_a_changed_block": [
            "packages/p/tests/test_calc.py::test_early", "packages/p/tests/test_calc.py::test_full"],
        # Both reached a function the selector narrowed: either could have
        # been left out, which is what makes this run count toward its bar.
        "failed_reaching_a_narrowed_block": [
            "packages/p/tests/test_calc.py::test_early", "packages/p/tests/test_calc.py::test_full"],
        # test_early FAILED and would have been left out: the result that
        # counts against the selector. test_a failed too and reached no
        # changed function: not this selector's.
        "failed_not_selected": ["packages/p/tests/test_calc.py::test_early"],
        # Both have a read record that shows no child process.
        "failed_coverage_cannot_speak_for": [],
        # A changed file that is not package source: no rule of this selector
        # speaks for it, and the row names it.
        "files_not_judged": ["packages/p/notes.md"],
    }
    # The bar, counted from that record: one run, and it is a miss.
    bar = _helper(repo, "statement-bar")
    assert bar.returncode == 1, bar.stdout + bar.stderr
    assert "a failed test was at risk : 1" in bar.stdout
    assert "AND THE SELECTOR LEFT TESTS OUT : 1 / 30" in bar.stdout
    assert "RUNS WITH A FAILED TEST LEFT OUT : 1" in bar.stdout
    assert "packages/p/tests/test_calc.py::test_early" in bar.stdout
    assert "verdict                   : MISSED" in bar.stdout


def test_a_change_with_no_package_source_still_names_the_files_it_does_not_judge(
        repo: Path) -> None:
    """A YAML catalogue and a script change, and no package source does. The
    selector has a rule for neither: the row must say so, not hold ``null``.
    The rest of the row is the answer for a change with no changed block, in
    the shape every reader of the row already reads: nothing selected, so no
    failed test was left out and none was at risk, and the bar counts the run
    as uninformative."""
    from hypergumbo_core import selection_index as si

    (repo / "packages/p/src/p/catalog.yaml").write_text("k: 1\n")
    (repo / "scripts").mkdir()
    (repo / "scripts/tool").write_text("echo 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "data")
    _git(repo, "branch", "-f", "base", "HEAD")
    si.open_index(repo.parent / "logs" / "index.sqlite").close()
    (repo / "packages/p/src/p/catalog.yaml").write_text("k: 2\n")
    (repo / "scripts/tool").write_text("echo 2\n")
    (repo / "junit.xml").write_text(_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    facts = _rows(repo, "runs.jsonl")[0]["by_statement"]
    assert facts == {
        "changed_blocks": 0, "answers": {}, "import_time_blocks": 0, "unknown_blocks": 0,
        "tests": 0, "by_block": 0,
        "failed_reaching_a_changed_block": [], "failed_reaching_a_narrowed_block": [],
        "failed_not_selected": [], "failed_coverage_cannot_speak_for": [],
        "files_not_judged": ["packages/p/src/p/catalog.yaml", "scripts/tool"],
    }
    bar = _helper(repo, "statement-bar")
    assert "hold the selector's answer : 1" in bar.stdout, bar.stdout
    assert "not counted" not in bar.stdout, "no reader may file it under a wrong reason"
    assert "a failed test was at risk : 0" in bar.stdout
    assert "RUNS WITH A FAILED TEST LEFT OUT : 0" in bar.stdout

    # A run with no change at all: the same row, naming no file.
    (repo / "packages/p/src/p/catalog.yaml").write_text("k: 1\n")
    (repo / "scripts/tool").write_text("echo 1\n")
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    row = _rows(repo, "runs.jsonl")[1]
    assert row["changed_files"] == []
    assert row["by_statement"]["files_not_judged"] == []
    assert (row["by_statement"]["changed_blocks"], row["by_statement"]["tests"]) == (0, 0)
    assert row["by_statement"]["failed_not_selected"] is None, "no junit report: did not look"


def test_a_failed_test_that_starts_python_is_not_left_out_and_the_record_says_why(
        repo: Path) -> None:
    """The same run, with test_early recorded starting ``python``. Coverage
    did not see what the child ran, so the selector does not narrow the test:
    it is selected, it was never at risk, and the row names it among the
    failed tests coverage cannot speak for. The index spells the test id
    absolutely and the read record relative to the repository."""
    calc = _calc_repo(repo, early_starts="subprocess.Popen:python")
    calc.write_text(_CALC.replace("b = a + 1", "b = a + 2"))
    (repo / "junit.xml").write_text(_CALC_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    facts = _rows(repo, "runs.jsonl")[0]["by_statement"]
    assert (facts["tests"], facts["by_block"]) == (2, 2)
    assert facts["failed_not_selected"] == []
    assert facts["failed_reaching_a_narrowed_block"] == [
        "packages/p/tests/test_calc.py::test_full"]
    assert facts["failed_coverage_cannot_speak_for"] == [
        "packages/p/tests/test_calc.py::test_early"]


def test_the_by_statement_facts_say_when_the_index_had_no_record_of_the_base(repo: Path) -> None:
    """The index was folded after the function had already been edited once:
    its records are of another version, and the row says every test was kept
    for that reason."""
    calc = _calc_repo(repo, index_saw=_CALC.replace("a = 1", "a = 100"))
    calc.write_text(_CALC.replace("b = a + 1", "b = a + 2"))
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    facts = _rows(repo, "runs.jsonl")[0]["by_statement"]
    assert facts["answers"] == {
        "no record of the block as it was: every test that reached it": 1}
    assert (facts["tests"], facts["by_block"]) == (2, 2)
    assert facts["failed_not_selected"] is None, "no junit report: did not look"
    assert facts["failed_reaching_a_narrowed_block"] is None
    # With the failed tests known: both reached the changed function, and
    # neither was at risk, because nothing was narrowed. Such a run says
    # nothing about the selector and does not count toward its bar.
    (repo / "junit.xml").write_text(_CALC_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    facts = _rows(repo, "runs.jsonl")[1]["by_statement"]
    assert len(facts["failed_reaching_a_changed_block"]) == 2
    assert facts["failed_reaching_a_narrowed_block"] == []
    bar = _helper(repo, "statement-bar")
    assert bar.returncode == 1 and "AND THE SELECTOR LEFT TESTS OUT : 0 / 30" in bar.stdout
    assert "verdict                   : NOT MET" in bar.stdout


def test_the_bar_command_exits_0_only_when_the_bar_is_met(repo: Path) -> None:
    runs = repo.parent / "logs" / "runs.jsonl"
    runs.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"at": "t", "kind": "explicit", "base": "b", "head": "h", "snapshot": f"s{n}",
             "failed": ["t::a"],
             "by_statement": {"unknown_blocks": 0, "failed_not_selected": [],
                              "tests": 1, "by_block": 2,
                              "failed_reaching_a_narrowed_block": ["t::a"]}}
            for n in range(30)]
    runs.write_text("".join(json.dumps(row) + "\n" for row in rows))
    bar = _helper(repo, "statement-bar")
    assert bar.returncode == 0, bar.stdout + bar.stderr
    assert "AND THE SELECTOR LEFT TESTS OUT : 30 / 30" in bar.stdout
    assert "verdict                   : MET" in bar.stdout


def test_the_by_statement_facts_count_the_blocks_the_index_has_never_seen(repo: Path) -> None:
    """The index knows calc.py through another function only. The edited one
    is a block it has never seen: zero tests is then no answer, and the row
    has to carry the count that says so."""
    calc = _calc_repo(repo, index_saw="def other():\n    return 0\n", block="other")
    calc.write_text(_CALC.replace("b = a + 1", "b = a + 2"))
    (repo / "junit.xml").write_text(_CALC_JUNIT)
    done = _helper(repo, "--junit", str(repo / "junit.xml"), "run-record",
                   "--kind", "explicit", "--exit", "1", "--base-branch", "base")
    assert done.returncode == 0, done.stderr
    facts = _rows(repo, "runs.jsonl")[0]["by_statement"]
    assert facts["unknown_blocks"] == 1 and facts["tests"] == 0
    assert facts["answers"] == {
        "the index has never seen this block: it cannot say which tests reach it": 1}


def test_a_selector_that_fails_does_not_lose_the_run_record(repo: Path) -> None:
    calc = _calc_repo(repo)
    calc.write_text(_CALC.replace("b = a + 1", "b = a + 2"))
    index = repo.parent / "logs" / "index.sqlite"
    index.write_bytes(b"this is not a database")
    done = _helper(repo, "run-record", "--kind", "selected", "--exit", "0",
                   "--base-branch", "base")
    assert done.returncode == 0
    (row,) = _rows(repo, "runs.jsonl")
    assert row["kind"] == "selected" and set(row["by_statement"]) == {"error"}


def _graph_survey(repo: Path, tree: str, edges: list[tuple[str, str]]) -> Path:
    """A survey where the cache would keep it, holding a small graph: a.py and
    b.py, three tests, and the given (source, target) edges between them."""
    paths = {"a": "packages/p/src/p/a.py", "b": "packages/p/src/p/b.py",
             "ta": "packages/p/tests/test_a.py", "tb": "packages/p/tests/test_b.py",
             "tl": "packages/p/tests/test_lost.py"}
    survey = repo.parent / "cache" / "results" / tree / "build" / "survey.json"
    survey.parent.mkdir(parents=True)
    survey.write_text(json.dumps({
        "nodes": [{"id": node, "path": path} for node, path in paths.items()],
        "edges": [{"src": src, "dst": dst} for src, dst in edges]}))
    return survey


def test_the_stale_graph_commands_keep_compare_and_report(repo: Path) -> None:
    out = repo.parent / "out"
    out.mkdir()
    (out / "changed.txt").write_text("packages/p/src/p/a.py\npackages/p/tests/test_edited.py\n")
    (out / "fresh1.txt").write_text(f"{repo}/packages/p/tests/test_a.py\n")

    # The first fresh slice: no stored graph to compare with, and it is kept.
    first = _graph_survey(repo, "s1", [("ta", "a")])
    done = _helper(repo, "stale-record", "--changed-files", str(out / "changed.txt"),
                   "--fresh-out", str(out / "fresh1.txt"), "--fresh-survey", str(first))
    assert "no comparison (no index, so no stored graph)" in done.stderr
    assert "graph rows: stored graph 1 (5 nodes, 1 edges" in done.stderr
    first_head = _git(repo, "rev-parse", "HEAD")

    # One commit later the fresh walk names a test the stored graph cannot:
    # in the new tree test_lost reaches a.py, an edge the old graph lacks, and
    # nothing that changed since the graph says so.
    (repo / "packages/p/src/p/b.py").write_text("B = 3\n")
    _git(repo, "commit", "-q", "-am", "three")
    second = _graph_survey(repo, "s2", [("ta", "a"), ("tl", "a")])
    (out / "fresh2.txt").write_text(
        f"{repo}/packages/p/tests/test_a.py\n{repo}/packages/p/tests/test_edited.py\n"
        f"{repo}/packages/p/tests/test_lost.py\n{repo}/packages/p/src/p/a.py\n")
    done = _helper(repo, "stale-record", "--changed-files", str(out / "changed.txt"),
                   "--fresh-out", str(out / "fresh2.txt"), "--fresh-survey", str(second),
                   "--fresh-seconds", "300")
    assert "STORED GRAPH LOST 1 TEST FILE(S)" in done.stderr
    assert "packages/p/tests/test_lost.py" in done.stderr
    assert "graph rows: stored graph 2" in done.stderr

    blind, compared = _rows(repo, "stale.jsonl")
    assert blind["stale"] is None and blind["why_no_comparison"] == "no index, so no stored graph"
    assert compared["changed_source"] == ["packages/p/src/p/a.py"]
    assert compared["stale"] == ["packages/p/tests/test_a.py"]
    assert compared["fresh_only"] == ["packages/p/tests/test_edited.py", "packages/p/tests/test_lost.py"]
    assert compared["fresh_only_unedited"] == ["packages/p/tests/test_lost.py"]
    assert compared["fresh_seconds"] == 300 and isinstance(compared["stale_seconds"], float)
    graph = compared["graph"]
    assert (graph["id"], graph["head"], graph["age_commits"], graph["dirty"]) == (
        1, first_head, 1, False)
    # b.py changed since the graph and is not this change's: it is seeded too.
    assert (graph["seeds"], graph["extra_seeds"]) == (3, 1)

    report = _helper(repo, "stale-report").stdout
    assert "compared            : 1" in report and "DISQUALIFIED" in report


def test_an_agreeing_stored_graph_is_reported_with_its_age(repo: Path) -> None:
    answer = repo.parent / "answer.txt"
    answer.write_text(f"{repo}/packages/p/tests/test_a.py\n")
    changed = repo.parent / "changed.txt"
    changed.write_text("packages/p/src/p/a.py\n")
    for tree in ("s1", "s2"):
        done = _helper(repo, "stale-record", "--changed-files", str(changed),
                       "--fresh-out", str(answer),
                       "--fresh-survey", str(_graph_survey(repo, tree, [("ta", "a")])))
    assert ("a stored graph 0 commit(s) old named every unedited test file the fresh walk "
            "named (1 fresh, 1 from the stored graph)") in done.stderr
    assert _rows(repo, "stale.jsonl")[1]["fresh_only_unedited"] == []


def test_the_fresh_graph_is_never_compared_with_itself(repo: Path) -> None:
    """A second fresh slice of the SAME tree and build must not read its own
    stored graph as an older one: that comparison can only agree."""
    answer = repo.parent / "answer.txt"
    answer.write_text(f"{repo}/packages/p/tests/test_a.py\n")
    survey = _graph_survey(repo, "s1", [("ta", "a")])
    for _ in range(2):
        done = _helper(repo, "stale-record", "--fresh-out", str(answer),
                       "--fresh-survey", str(survey))
    assert "no comparison (no usable stored graph: graph 1 is of this very tree)" in done.stderr
    assert [row["stale"] for row in _rows(repo, "stale.jsonl")] == [None, None]


def test_a_comparison_that_fails_is_stored_as_no_comparison_with_the_error(repo: Path) -> None:
    """The row must be written whatever happens to the stored graphs: here the
    index path is a directory, which no index can be opened from."""
    answer = repo.parent / "answer.txt"
    answer.write_text(f"{repo}/packages/p/tests/test_a.py\n")
    (repo.parent / "logs" / "index.sqlite").mkdir(parents=True)
    done = _helper(repo, "stale-record", "--fresh-out", str(answer),
                   "--fresh-survey", str(_graph_survey(repo, "s1", [("ta", "a")])))
    assert done.returncode == 0
    (row,) = _rows(repo, "stale.jsonl")
    assert row["stale"] is None
    assert row["why_no_comparison"].startswith("the selection from the stored graph failed: ")
    assert row["fresh"] == ["packages/p/tests/test_a.py"]


def test_no_identified_fresh_graph_is_no_comparison_and_nothing_kept(repo: Path) -> None:
    answer = repo.parent / "answer.txt"
    answer.write_text("")
    done = _helper(repo, "stale-record", "--fresh-out", str(answer), "--why", "a cache hit")
    assert "no comparison (a cache hit)" in done.stderr and "graph rows" not in done.stderr
    assert not (repo.parent / "logs" / "index.sqlite").exists()


# ── the wall-time line ────────────────────────────────────────────────────────

def test_the_wall_report_command_prints_the_line_for_the_run_it_is_given(repo: Path) -> None:
    junit = repo / "junit.xml"
    junit.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="packages.p.tests.test_a" name="test_a" time="30.5"/>'
        '<testcase classname="packages.p.tests.test_a" name="test_b" time="1.5"/>'
        '</testsuite></testsuites>')
    under = _helper(repo, "--junit", str(junit), "wall-report", "--total", "41", "--gate", "6",
                    "--selection", "2", "--selection-name", "the stored graph", "--tests", "19")
    assert under.returncode == 0, under.stderr
    assert under.stdout.strip() == (
        "smart-test: 41 s to the end of the tests (local target 60 s): the tests 19 s, "
        "the rest 14 s, the type gate 6 s, the stored graph 2 s (2 tests, 32 test-seconds)")
    over = _helper(repo, "--junit", str(junit), "wall-report", "--total", "263", "--gate", "5",
                   "--selection", "330", "--tests", "244")
    assert over.stdout.strip().startswith(
        "smart-test: 263 s to the end of the tests, 203 s OVER the 60 s local target. "
        "Largest first: the analysis 330 s, the tests 244 s, the type gate 5 s")
    assert over.stdout.strip().endswith("Slowest test: 30.5 s packages.p.tests.test_a::test_a")
    # No junit report: said, and no test count invented.
    bare = _helper(repo, "wall-report", "--total", "3")
    assert bare.stdout.strip() == ("smart-test: 3 s to the end of the tests (local target 60 s): "
                                   "the rest 3 s (no junit report)")


def _function_body(name: str) -> str:
    """The text of shell function ``name`` in smart-test, to its closing brace."""
    text = _SMART_TEST.read_text()
    start = text.index(f"\n{name}() {{\n")
    return text[start:text.index("\n}\n", start)]


def test_smart_test_prints_the_wall_line_after_every_run_that_reached_pytest() -> None:
    """In run_pytest, where every run that reaches pytest passes; with the
    whole elapsed time, the type gate, the selection step and pytest's own
    time; never in CI; and never able to fail the run."""
    body = _function_body("run_pytest")
    start = body.index(" wall-report ")
    call = body[body.rindex("if [[", 0, start):body.index("fi", start)]
    assert '[[ -z "${CI:-}" ]]' in call
    for argument in ('--total "$SECONDS"', '--gate "${MYPY_GATE_SECONDS:-0}"',
                     '--selection "${SLICE_DURATION_S:-0}"',
                     '--tests "$((SECONDS - pytest_start_s))"', '--junit "$JUNIT_XML"'):
        assert argument in call, argument
    assert call.rstrip().endswith("|| true")
    # pytest's own time starts just before pytest and after the old report is removed.
    # (The last pytest call of the function: the --raw one before it replaces
    # the shell and reports nothing.)
    timed = body.rindex(" pytest $test_targets")
    assert 0 < timed - body.index("local pytest_start_s=$SECONDS") < 200
    # The type gate is timed around the gate itself.
    text = _SMART_TEST.read_text()
    gate = text.index('"$TOOLS_ROOT/scripts/check-mypy-ratchet" --mode=strict')
    assert "MYPY_GATE_START_S=$SECONDS" in text[gate - 80:gate]
    assert "MYPY_GATE_SECONDS=$((SECONDS - MYPY_GATE_START_S))" in text[gate:gate + 200]
