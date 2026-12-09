# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pass cache as ``scripts/smart-test`` applies it.

``hypergumbo_core.pass_cache`` holds the rules and ``coverage-select``'s
commands gather the facts (each tested on its own). Here: that smart-test asks
only when it may, runs exactly the files the plan leaves, gives the coverage
gate the merged copy and not its own data, says in words when no test ran,
and leaves the manifest alone.

The bash blocks are lifted verbatim out of the script and run against a stub
helper, as in ``test_smart_test_recorders.py``.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_TEXT = (_REPO / "scripts" / "smart-test").read_text(encoding="utf-8")
_LINES = _TEXT.splitlines()

_PLAN_FIRST = 'if [[ "$RUN_RECORDS" == "true" ]] && [[ "$USER_PYTEST_ARGS" -eq 0 ]]; then'
_ALL_FIRST = ('if [[ -n "$PASS_CACHE_PLAN" ]] && '
              '[[ -z "$(echo "$RUN_ORDER" | sed \'/^$/d\')" ]]; then')

#: A helper that logs its arguments and, asked for a plan, skips ``{skip}``.
#: ``{leaves}`` names which of its three files it writes: a helper that died
#: exits 0 like one that lived, so what it left is all a caller can go by.
_STUB = """#!/usr/bin/env bash
( IFS='|'; printf '%s\\n' "$*" ) >> "{calls}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --out-skip) [[ "{leaves}" == *skip* ]] && printf '{skip}' > "$2"; shift ;;
        --begun-out) [[ "{leaves}" == *begun* ]] && echo '{{}}' > "$2"; shift ;;
        --out-plan) [[ "{leaves}" == *plan* ]] && echo '{{}}' > "$2"; shift ;;
    esac
    shift
done
exit {rc}
"""


def _block(first: str) -> str:
    start = next(i for i, ln in enumerate(_LINES) if ln == first)
    end = next(i for i in range(start + 1, len(_LINES)) if _LINES[i] == "fi")
    return "\n".join(_LINES[start:end + 1])


def _plan_block() -> str:
    """The plan block with the three lines above it that reset its variables:
    the block only ever sets them, so a run must start from empty."""
    start = next(i for i, ln in enumerate(_LINES) if ln == _PLAN_FIRST)
    reset = _LINES[start - 3:start]
    assert reset == ['PASS_CACHE_GATED=""', 'PASS_CACHE_PLAN=""', 'PASS_CACHE_BEGUN=""']
    return "\n".join(reset) + "\n" + _block(_PLAN_FIRST)


def _function(name: str) -> str:
    start = next(i for i, ln in enumerate(_LINES) if ln == f"{name}() {{")
    end = next(i for i in range(start + 1, len(_LINES)) if _LINES[i] == "}")
    return "\n".join(_LINES[start:end + 1])


def _bash(script: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script], capture_output=True,  # noqa: S607
                          text=True, cwd=str(cwd))


def _stub(tmp_path: Path, *, skip: str = "", rc: int = 0,
          leaves: str = "begun skip plan") -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    (tmp_path / ".ci").mkdir(exist_ok=True)
    calls = tmp_path / "helper.calls"
    (scripts / "coverage-select").write_text(
        _STUB.format(calls=calls, skip=skip, rc=rc, leaves=leaves))
    (scripts / "coverage-select").chmod(0o755)
    return calls


def _plan(tmp_path: Path, *, setup: tuple[str, ...] = (), skip: str = "", rc: int = 0,
          leaves: str = "begun skip plan") -> tuple[list[str], dict[str, str]]:
    """Drive the real plan block. Returns (helper calls, the variables left)."""
    calls = _stub(tmp_path, skip=skip, rc=rc, leaves=leaves)
    for stale in ("run-begin.json", "pass-cache-plan.json"):
        (tmp_path / ".ci" / stale).write_text("left by an earlier run")
    script = "\n".join([
        "set -euo pipefail",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        'RUN_RECORDS=true', 'USER_PYTEST_ARGS=0', 'SELECT_PASS_CACHE=true',
        'RUN_ORDER=$(printf "t/test_c.py\\nt/test_a.py\\nt/test_b.py")',
        'AFFECTED_TESTS=$(printf "t/test_a.py\\nt/test_b.py\\nt/test_c.py")',
        'LOCAL_CHANGED_SOURCE_FILES=$(printf "src/hub.py\\nsrc/leaf.py")',
        "TARGETED_TEST_COUNT=3",
        *setup,
        "PASS_CACHE_GATED=stale PASS_CACHE_PLAN=stale PASS_CACHE_BEGUN=stale",
        _plan_block(),
        'echo "GATED=$PASS_CACHE_GATED"', 'echo "PLAN=$PASS_CACHE_PLAN"',
        'echo "BEGUN=$PASS_CACHE_BEGUN"', 'echo "COUNT=$TARGETED_TEST_COUNT"',
        'echo "ORDER=$(echo "$RUN_ORDER" | tr "\\n" ",")"',
        'echo "AFFECTED=$(echo "$AFFECTED_TESTS" | tr "\\n" ",")"',
    ])
    done = _bash(script, tmp_path)
    assert "AFFECTED=" in done.stdout, done.stderr
    left = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    return (calls.read_text().splitlines() if calls.exists() else []), left


class TestThePlanBlock:
    def test_the_files_the_plan_skips_leave_the_run_and_nothing_else_does(self, tmp_path) -> None:
        calls, left = _plan(tmp_path, skip="t/test_a.py\\nt/test_c.py\\n")
        assert left["ORDER"] == "t/test_b.py,"
        assert left["AFFECTED"] == "t/test_b.py,", "the by-statement step sees the same set"
        assert left["COUNT"] == "1", "the summary counts the files that run"
        assert left["PLAN"] == f"{tmp_path}/.ci/pass-cache-plan.json"
        assert left["BEGUN"] == f"{tmp_path}/.ci/run-begin.json"
        assert left["GATED"] == f"{tmp_path}/.ci/pass-cache-gated.txt"
        assert (tmp_path / ".ci/pass-cache-gated.txt").read_text() == "src/hub.py\nsrc/leaf.py\n"
        (call,) = calls
        assert re.fullmatch(
            re.escape(f"--repo-root|{tmp_path}|pass-plan|--run-set|") + r"[^|]+"
            + re.escape(f"|--gated|{tmp_path}/.ci/pass-cache-gated.txt"
                        f"|--begun-out|{tmp_path}/.ci/run-begin.json|--out-skip|") + r"[^|]+"
            + re.escape(f"|--out-plan|{tmp_path}/.ci/pass-cache-plan.json"
                        "|--base-branch|origin/dev"), call), call

    def test_the_helper_is_given_the_run_order_as_it_stands(self, tmp_path) -> None:
        """Captured by a stub that copies the run set aside."""
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (tmp_path / ".ci").mkdir()
        (scripts / "coverage-select").write_text(
            "#!/usr/bin/env bash\nwhile [[ $# -gt 0 ]]; do\n"
            f'  [[ "$1" == "--run-set" ]] && cp "$2" "{tmp_path}/seen.txt"\n'
            '  [[ "$1" == "--out-skip" ]] && : > "$2"\n  shift\ndone\n')
        (scripts / "coverage-select").chmod(0o755)
        script = "\n".join([
            "set -euo pipefail", f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
            "RUN_RECORDS=true USER_PYTEST_ARGS=0 SELECT_PASS_CACHE=true TARGETED_TEST_COUNT=2",
            'RUN_ORDER=$(printf "t/test_c.py\\n\\nt/test_a.py")', 'AFFECTED_TESTS="$RUN_ORDER"',
            'LOCAL_CHANGED_SOURCE_FILES=""', _plan_block(), "echo DONE"])
        assert "DONE" in _bash(script, tmp_path).stdout
        assert (tmp_path / "seen.txt").read_text() == "t/test_c.py\nt/test_a.py\n"

    def test_nothing_to_skip_leaves_the_run_as_it_was(self, tmp_path) -> None:
        calls, left = _plan(tmp_path)
        assert len(calls) == 1
        assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"
        assert left["PLAN"] == "" and left["COUNT"] == "3"
        assert left["BEGUN"] == f"{tmp_path}/.ci/run-begin.json", (
            "the tree was read once; run_pytest does not read it again")

    def test_a_dead_helper_skips_nothing_and_the_run_reads_its_own_tree(self, tmp_path) -> None:
        """It exits 0 dead or alive and left nothing. The files an EARLIER run
        left are gone before it is called, so none of them is believed."""
        for number, rc in enumerate((0, 3)):
            root = tmp_path / str(number)
            root.mkdir()
            calls, left = _plan(root, skip="t/test_a.py\\n", rc=rc, leaves="")
            assert len(calls) == 1
            assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"
            assert left["PLAN"] == "" and left["BEGUN"] == ""
            assert not (root / ".ci/run-begin.json").exists()
            assert not (root / ".ci/pass-cache-plan.json").exists()

    def test_a_skip_list_without_its_plan_is_not_acted_on(self, tmp_path) -> None:
        """The helper died between the two: nothing justifies the list."""
        _calls, left = _plan(tmp_path, skip="t/test_a.py\\n", leaves="begun skip")
        assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"
        assert left["PLAN"] == "" and left["COUNT"] == "3"
        assert left["BEGUN"] == f"{tmp_path}/.ci/run-begin.json", "the tree was read"

    def test_a_skip_list_without_a_reading_of_the_tree_is_not_acted_on(self, tmp_path) -> None:
        _calls, left = _plan(tmp_path, skip="t/test_a.py\\n", leaves="skip plan")
        assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"
        assert (left["PLAN"], left["BEGUN"]) == ("", "")

    def test_the_switch_off_asks_nothing_and_still_lets_the_run_leave_a_record(
            self, tmp_path) -> None:
        calls, left = _plan(tmp_path, setup=("SELECT_PASS_CACHE=false",), skip="t/test_a.py\\n")
        assert calls == []
        assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"
        assert left["GATED"] == f"{tmp_path}/.ci/pass-cache-gated.txt"
        assert left["PLAN"] == "" and left["BEGUN"] == ""

    def test_a_run_that_leaves_no_record_or_has_pytest_arguments_stays_out(self, tmp_path) -> None:
        """Its outcome is not what a record describes: it neither leans on one
        nor leaves one to lean on."""
        for number, setup in enumerate((("RUN_RECORDS=false",), ("USER_PYTEST_ARGS=2",))):
            root = tmp_path / str(number)
            root.mkdir()
            calls, left = _plan(root, setup=setup, skip="t/test_a.py\\n")
            assert calls == []
            assert (left["GATED"], left["PLAN"], left["BEGUN"]) == ("", "", "")
            assert left["ORDER"] == "t/test_c.py,t/test_a.py,t/test_b.py,"


def _all_skipped(tmp_path: Path, *, setup: tuple[str, ...], gate_rc: int = 0) -> tuple[int, str]:
    script = "\n".join([
        "set -euo pipefail",
        f'PYTEST_LOG="{tmp_path}/pytest.log"', 'echo "an earlier run" > "$PYTEST_LOG"',
        'LOCAL_CHANGED_SOURCE_FILES="src/hub.py"',
        f'pass_cache_gate() {{ echo "GATE|$1|$2|$3"; return {gate_rc}; }}',
        *setup,
        _block(_ALL_FIRST),
        'echo "WENT ON TO PYTEST"',
    ])
    done = _bash(script, tmp_path)
    return done.returncode, done.stdout


class TestEveryFileSkipped:
    def test_no_test_runs_and_the_run_says_so(self, tmp_path) -> None:
        rc, out = _all_skipped(tmp_path, setup=('PASS_CACHE_PLAN="/p.json"', 'RUN_ORDER=""'))
        assert rc == 0 and "WENT ON TO PYTEST" not in out
        assert "✅ No test ran: the recorded run vouches for every selected test file" in out
        assert "--no-pass-cache" in out
        assert "GATE|/p.json||src/hub.py" in out, "the gate answers on the kept lines alone"
        log = (tmp_path / "pytest.log").read_text()
        assert "No test ran" in log and "an earlier run" not in log

    def test_a_red_gate_is_a_red_run(self, tmp_path) -> None:
        rc, out = _all_skipped(tmp_path, gate_rc=1,
                               setup=('PASS_CACHE_PLAN="/p.json"', 'RUN_ORDER=""'))
        assert rc == 1 and "WENT ON TO PYTEST" not in out

    def test_with_no_gated_file_there_is_no_gate_to_ask(self, tmp_path) -> None:
        rc, out = _all_skipped(tmp_path, setup=(
            'PASS_CACHE_PLAN="/p.json"', 'RUN_ORDER=""', 'LOCAL_CHANGED_SOURCE_FILES=""'))
        assert rc == 0 and "GATE|" not in out and "No test ran" in out

    def test_a_run_with_a_file_left_goes_on(self, tmp_path) -> None:
        rc, out = _all_skipped(tmp_path, setup=(
            'PASS_CACHE_PLAN="/p.json"', 'RUN_ORDER="t/test_b.py"'))
        assert rc == 0 and "WENT ON TO PYTEST" in out and "No test ran" not in out

    def test_an_empty_selection_without_a_plan_is_not_this_case(self, tmp_path) -> None:
        """Nothing was skipped: an empty run set is some other fault, and the
        run's own rules for it apply."""
        rc, out = _all_skipped(tmp_path, setup=('PASS_CACHE_PLAN=""', 'RUN_ORDER=""'))
        assert rc == 0 and "WENT ON TO PYTEST" in out and "No test ran" not in out


def _gate(tmp_path: Path, *, run_data: str, merge_rc: int = 0, gate_rc: int = 0) -> tuple[
        int, str, list[str]]:
    calls = _stub(tmp_path, rc=merge_rc)
    script = "\n".join([
        "set -uo pipefail",
        # Unset, not left alone: the run this test is part of may itself have
        # been given its coverage data file through the environment.
        "unset COVERAGE_FILE",
        f'REPO_ROOT="{tmp_path}"', f'TOOLS_ROOT="{tmp_path}"',
        f'PYTEST_LOG="{tmp_path}/pytest.log"',
        'scoped_coverage_gate() { echo "DATA=${COVERAGE_FILE:-unset}"; '
        f'( IFS="|"; echo "ARGS=$*" ); return {gate_rc}; }}',
        _function("pass_cache_gate"),
        f'pass_cache_gate "/p.json" "{run_data}" "src/hub.py" "a hint"',
        'echo "RC=$?"', 'echo "AFTER=${COVERAGE_FILE:-unset}"',
    ])
    done = _bash(script, tmp_path)
    rc = int(done.stdout.split("RC=")[1].split()[0])
    return rc, done.stdout, calls.read_text().splitlines() if calls.exists() else []


class TestTheGateAfterASkip:
    def test_the_gate_reads_the_merged_copy_and_not_the_runs_own_data(self, tmp_path) -> None:
        rc, out, calls = _gate(tmp_path, run_data=f"{tmp_path}/.coverage")
        merged = f"{tmp_path}/.ci/pass-cache.coverage"
        assert rc == 0
        assert calls == [f"--repo-root|{tmp_path}|pass-merge|--coverage-db|{tmp_path}/.coverage"
                         f"|--plan|/p.json|--out|{merged}"]
        assert f"DATA={merged}" in out
        assert "AFTER=unset" in out, "only the gate reads the copy"
        args = out.split("ARGS=")[1].splitlines()[0].split("|")
        assert args[:3] == ["src/hub.py", "", "a hint"]
        assert "--no-pass-cache gives the whole run's verdict" in args[3]

    def test_with_no_run_no_data_is_named(self, tmp_path) -> None:
        """A stale file from an earlier run must not stand in for this one."""
        _rc, _out, calls = _gate(tmp_path, run_data="")
        assert calls == [f"--repo-root|{tmp_path}|pass-merge|--plan|/p.json"
                         f"|--out|{tmp_path}/.ci/pass-cache.coverage"]

    def test_a_red_gate_is_passed_on(self, tmp_path) -> None:
        assert _gate(tmp_path, run_data="x", gate_rc=1)[0] == 1

    def test_a_merge_that_fails_is_red_and_the_gate_is_not_asked(self, tmp_path) -> None:
        rc, out, _calls = _gate(tmp_path, run_data="x", merge_rc=2)
        assert rc == 1 and "DATA=" not in out
        assert "could not merge the skipped files' coverage" in out
        assert "could not merge" in (tmp_path / "pytest.log").read_text()


class TestWhereItSits:
    def test_the_switches(self) -> None:
        assert re.search(r"^\s*--no-pass-cache\) SELECT_PASS_CACHE=false ;;$", _TEXT, re.MULTILINE)
        default = _TEXT.index("SELECT_PASS_CACHE=true")
        assert default < _TEXT.index(
            '[[ "${SMART_TEST_PASS_CACHE:-1}" == "0" ]] && SELECT_PASS_CACHE=false')
        assert default < _TEXT.index("--no-pass-cache) SELECT_PASS_CACHE=false")

    def test_the_environment_switch_turns_it_off(self, tmp_path) -> None:
        line = '[[ "${SMART_TEST_PASS_CACHE:-1}" == "0" ]] && SELECT_PASS_CACHE=false'
        # Unset, not left alone: the run this test is part of may itself have
        # been started with the switch off.
        for value, expected in (("0", "false"), ("1", "true"), (None, "true")):
            setting = ("unset SMART_TEST_PASS_CACHE" if value is None
                       else f"SMART_TEST_PASS_CACHE={value}")
            done = _bash(f'{setting}\nSELECT_PASS_CACHE=true\n{line}\necho "$SELECT_PASS_CACHE"',
                         tmp_path)
            assert done.stdout.strip() == expected

    def test_ci_a_nested_run_and_target_mode_never_use_it(self) -> None:
        guard = _TEXT.index('if [[ -n "${CI:-}" ]] || [[ -n "$STARTED_UNDER_SMART_TEST" ]] '
                            '|| [[ "$TARGET_MODE" == "true" ]]; then')
        end = _TEXT.index("\nfi\n", guard)
        assert "SELECT_PASS_CACHE=false" in _TEXT[guard:end]
        assert "RUN_RECORDS=false" in _TEXT[guard:end]

    def test_the_callers_own_pytest_arguments_are_counted_before_any_is_added(self) -> None:
        counted = _TEXT.index("USER_PYTEST_ARGS=${#PYTEST_ARGS[@]}")
        assert _TEXT.index("for arg in \"$@\"; do") < counted
        assert counted < _TEXT.index("FAIL_GRACE_ARGS=()")

    def test_it_is_below_the_seam_and_before_the_tests(self) -> None:
        """The manifest is written before the plan shrinks the run, so CI runs
        every selected file; the gate after a skip comes after the fold."""
        plan = _TEXT.index(_PLAN_FIRST)
        assert _TEXT.index('MANIFEST_TESTS="$AFFECTED_TESTS"') < plan
        assert _TEXT.rindex("=== DESELECTED_TESTS ===") < plan, "the manifest is written"
        run = _TEXT.index('run_pytest "$RUN_ORDER" "${FAIL_GRACE_ARGS[@]}" '
                          '${STATEMENT_ARGS[@]+"${STATEMENT_ARGS[@]}"}')
        by_statement = _TEXT.index('by_statement_left_out "$LOCAL_CHANGED_FILES"', plan)
        assert plan < _TEXT.index(_ALL_FIRST) < by_statement < run
        fold = _TEXT.index("\nfold_selection_index\n", run)
        assert fold < _TEXT.index('pass_cache_gate "$PASS_CACHE_PLAN" "$REPO_ROOT/.coverage"')

    def test_a_run_that_skipped_stores_no_shadow_observation(self) -> None:
        """Its junit lacks the skipped files: the comparison would read as a
        failed join and the observation would be dropped as untrustworthy."""
        assert ('if [[ "$SELECT_SHADOW" == "true" ]] && [[ -n "$CHANGED_FILES" ]] '
                '&& [[ -z "$PASS_CACHE_PLAN" ]]; then') in _TEXT

    def test_the_run_record_is_given_the_gated_files_and_the_plan(self) -> None:
        body = _function("run_pytest")
        assert ('${PASS_CACHE_GATED:+--keep-coverage "${REPO_ROOT:-$PWD}/.coverage" '
                '--gated "$PASS_CACHE_GATED"}') in body
        assert '${PASS_CACHE_PLAN:+--plan "$PASS_CACHE_PLAN"} || true' in body
        # Which tests used each shared fixture or cached function: without it
        # no shared line is ever lent.
        assert ('${PASS_CACHE_GATED:+--source-reads "${REPO_ROOT:-$PWD}/.ci/source-reads"}'
                in body)
