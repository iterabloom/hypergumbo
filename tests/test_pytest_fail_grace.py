# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--fail-grace``: a red run stops soon after its first failure.

Without it, a failing pytest run executes its whole selection to the end —
tens of minutes for a large per-PR selection — although the verdict was
decided at the first failure. ``--fail-grace=N`` lets the run continue N
seconds after the first failure, so failures that arrive together are all
reported, and then stops it. (history: WI-fipuf)

Each test here runs pytest on a throwaway project in a subprocess, with and
without pytest-xdist, because the two stop a session by different switches.
"""

# covers: scripts/pytest_plugins/pytest_fail_grace.py
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "scripts" / "pytest_plugins"

#: One early failure, then four seconds of slow passing tests.
_PROJECT = {
    "test_a_first.py": "def test_bad():\n    assert False\n",
    "test_b_slow.py": (
        "import time\nimport pytest\n\n"
        "@pytest.mark.parametrize('i', range(40))\n"
        "def test_slow(i):\n    time.sleep(0.1)\n"
    ),
}


def _run(tmp_path: Path, *args: str, files: dict | None = None) -> subprocess.CompletedProcess:
    for name, text in (files or _PROJECT).items():
        (tmp_path / name).write_text(text)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))}
    env["PYTHONPATH"] = str(PLUGIN_DIR)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "pytest_fail_grace",
         "-o", "addopts=", "-p", "no:cacheprovider", "-q", "--rootdir", str(tmp_path),
         *args, str(tmp_path)],
        capture_output=True, text=True, cwd=tmp_path, env=env)


def _passed(done: subprocess.CompletedProcess) -> int:
    import re

    match = re.search(r"(\d+) passed", done.stdout)
    return int(match.group(1)) if match else 0


@pytest.mark.parametrize("workers", ["0", "2"])
def test_the_run_stops_soon_after_the_first_failure(tmp_path: Path, workers: str) -> None:
    done = _run(tmp_path, "--fail-grace=0.5", "-n", workers)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "1 failed" in done.stdout
    assert "fail-grace: stopped 0.5s after the first failure" in done.stdout
    assert _passed(done) < 40, "every slow test still ran"


@pytest.mark.parametrize("workers", ["0", "2"])
def test_without_the_option_the_run_goes_to_the_end(tmp_path: Path, workers: str) -> None:
    """The control: the same project, and nothing stops it."""
    done = _run(tmp_path, "-n", workers)
    assert done.returncode == 1
    assert _passed(done) == 40


def test_a_green_run_is_untouched(tmp_path: Path) -> None:
    done = _run(tmp_path, "--fail-grace=0.1", "-n", "2",
                files={"test_b_slow.py": _PROJECT["test_b_slow.py"]})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _passed(done) == 40
    assert "fail-grace" not in done.stdout


def test_failures_inside_the_grace_period_are_all_reported(tmp_path: Path) -> None:
    """Why there is a grace period at all, and not ``-x``."""
    files = {
        "test_a_first.py": "def test_bad():\n    assert False\n",
        "test_b_second.py": "import time\n\ndef test_also_bad():\n    time.sleep(0.3)\n    assert False\n",
        "test_c_slow.py": _PROJECT["test_b_slow.py"],
    }
    done = _run(tmp_path, "--fail-grace=1.5", "-n", "0", files=files)
    assert done.returncode == 1
    assert "2 failed" in done.stdout
    assert _passed(done) < 40


def test_an_expected_failure_does_not_start_the_clock(tmp_path: Path) -> None:
    files = {
        "test_a_first.py": (
            "import pytest\n\n@pytest.mark.xfail\ndef test_known():\n    assert False\n"
        ),
        "test_b_slow.py": _PROJECT["test_b_slow.py"],
    }
    done = _run(tmp_path, "--fail-grace=0.1", "-n", "0", files=files)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _passed(done) == 40


def test_the_stop_names_how_to_see_every_failure(tmp_path: Path) -> None:
    done = _run(tmp_path, "--fail-grace=0.5", "-n", "0")
    assert "--fail-grace=0" in done.stdout


def test_zero_turns_it_off(tmp_path: Path) -> None:
    done = _run(tmp_path, "--fail-grace=0", "-n", "0")
    assert done.returncode == 1
    assert _passed(done) == 40


# ── smart-test's side: the order it runs in, and which runs use the rule ─────

SMART_TEST = REPO_ROOT / "scripts" / "smart-test"


def _order_block(affected: str, changed_tests: str = "", coverage: str = "",
                 citations: str = "", readers: str | None = "") -> tuple[list[str], list[str]]:
    """Drive the shipped run-order block, extracted from smart-test. Returns
    (the order, the front lines). ``readers=None`` leaves READ_TESTS unset,
    as a run with the read-record union off does."""
    text = SMART_TEST.read_text(encoding="utf-8")
    start = text.index("RUN_ORDER_FRONT=$( {")
    end = text.index("} | awk 'NF && !seen[$0]++')", start) + len("} | awk 'NF && !seen[$0]++')")
    script = "\n".join([
        "set -euo pipefail",
        f"AFFECTED_TESTS=${affected!r}",  # $'...': bash reads the \\n
        f"CHANGED_TEST_FILES=${changed_tests!r}",  # $'...': bash reads the \\n
        f"COVERAGE_UNION_ADDS=${coverage!r}",  # $'...': bash reads the \\n
        f"CITATION_GATE_TESTS=${citations!r}",  # $'...': bash reads the \\n
        "" if readers is None else f"READ_TESTS=${readers!r}",  # $'...': bash reads the \\n
        text[start:end],
        'echo "$RUN_ORDER"', "echo ==", 'echo "$RUN_ORDER_FRONT"',
    ])
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    order, front = done.stdout.split("==\n")
    return order.split(), [line for line in front.splitlines() if line]


def _run_order(affected: str, **groups: str | None) -> list[str]:
    return _order_block(affected, **groups)[0]


def test_the_likely_failures_run_first() -> None:
    order = _run_order("t/a.py\nt/b.py\nt/c.py\nt/d.py\nt/e.py", changed_tests="t/e.py",
                       coverage="t/d.py", citations="t/c.py", readers="t/b.py")
    assert order == ["t/e.py", "t/d.py", "t/c.py", "t/b.py", "t/a.py"]


def test_a_test_recorded_reading_a_changed_file_runs_before_the_rest() -> None:
    """The repository-wide checks: they import nothing they check, so no
    other rule fronts them, and by name they sort last."""
    assert _run_order("pkg/test_a.py\npkg/test_b.py\ntests/test_gate.py",
                      readers="tests/test_gate.py") == [
        "tests/test_gate.py", "pkg/test_a.py", "pkg/test_b.py"]
    assert _run_order("pkg/test_a.py\ntests/test_gate.py", readers=None) == [
        "pkg/test_a.py", "tests/test_gate.py"], "the union off: no such group, no error"


_COST_STUB = """#!/usr/bin/env bash
( IFS='|'; printf '%s\\n' "$*" ) >> "{calls}"
while [[ $# -gt 0 ]]; do
    case "$1" in --run-set) cat "$2" > "{calls}.set" ;; --front) cat "$2" > "{calls}.front" ;; esac
    shift
done
printf '{answer}'
exit {rc}
"""


def _cost_order(tmp_path: Path, *, answer: str, order: str = "t/a.py\nt/b.py\nt/c.py",
                setup: tuple[str, ...] = (), rc: int = 0) -> tuple[list[str], list[str]]:
    """Drive the shipped cheapest-first block with a helper that answers
    ``answer``. Returns (the order left, the helper's calls)."""
    text = SMART_TEST.read_text(encoding="utf-8")
    start = text.index("if [[ \"${SMART_TEST_COST_ORDER:-1}\" != \"0\" ]]")
    end = text.index('    rm -f "$_ord_set" "$_ord_front"\nfi\n', start)
    block = text[start:end] + '    rm -f "$_ord_set" "$_ord_front"\nfi\n'
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    calls = tmp_path / "calls"
    (scripts / "coverage-select").write_text(_COST_STUB.format(calls=calls, answer=answer, rc=rc))
    (scripts / "coverage-select").chmod(0o755)
    script = "\n".join([
        "set -euo pipefail", f'TOOLS_ROOT="{tmp_path}"', f'REPO_ROOT="{tmp_path}"',
        f"RUN_ORDER=${order!r}",  # $'...': bash reads the \\n
        "RUN_ORDER_FRONT=$'reads_changed\\tt/c.py'", *setup, block, 'echo "$RUN_ORDER"',
    ])
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.split(), (calls.read_text().splitlines() if calls.exists() else [])


def test_the_run_is_handed_over_in_the_order_the_cost_rule_gives(tmp_path: Path) -> None:
    order, calls = _cost_order(tmp_path, answer="t/c.py\\nt/a.py\\nt/b.py\\n")
    assert order == ["t/c.py", "t/a.py", "t/b.py"]
    assert len(calls) == 1 and f"--repo-root|{tmp_path}|run-order|--run-set|" in calls[0]
    assert (tmp_path / "calls.set").read_text().split() == ["t/a.py", "t/b.py", "t/c.py"]
    assert (tmp_path / "calls.front").read_text() == "reads_changed\tt/c.py\n"


@pytest.mark.parametrize("answer", [
    "",                                   # no timing store: the helper says nothing
    "t/c.py\\nt/a.py\\n",                 # a file dropped
    "t/c.py\\nt/a.py\\nt/b.py\\nt/d.py\\n",   # a file added
    "t/c.py\\nt/a.py\\nt/a.py\\n",        # one twice in place of another
])
def test_an_answer_that_is_not_the_same_files_is_not_taken(tmp_path: Path, answer: str) -> None:
    """An order never adds or drops a test, whatever the helper says."""
    order, calls = _cost_order(tmp_path, answer=answer)
    assert order == ["t/a.py", "t/b.py", "t/c.py"] and len(calls) == 1


def test_a_dead_helper_leaves_the_order_as_it_was(tmp_path: Path) -> None:
    order, _calls = _cost_order(tmp_path, answer="t/c.py\\nt/a.py\\nt/b.py\\n", rc=3)
    assert order == ["t/a.py", "t/b.py", "t/c.py"]


@pytest.mark.parametrize("setup", ["SMART_TEST_COST_ORDER=0", "TARGET_MODE=true", "RUN_ORDER="])
def test_the_cost_rule_is_not_asked(tmp_path: Path, setup: str) -> None:
    """Switched off; another repository's tests (the timings are this one's);
    nothing to order."""
    order, calls = _cost_order(tmp_path, answer="t/c.py\\nt/a.py\\nt/b.py\\n", setup=(setup,))
    assert calls == []
    assert order == ([] if setup == "RUN_ORDER=" else ["t/a.py", "t/b.py", "t/c.py"])


def test_the_cost_rule_comes_after_the_blocks_and_before_the_order_is_used() -> None:
    text = SMART_TEST.read_text(encoding="utf-8")
    blocks = text.index("RUN_ORDER_FRONT=$( {")
    cost = text.index('if [[ "${SMART_TEST_COST_ORDER:-1}" != "0" ]]')
    written = text.index('echo "$RUN_ORDER" | sed \'/^$/d\' > "$SMART_TEST_SELECTION_OUT/run-order.txt"')
    assert blocks < cost < written < text.index('run_pytest "$RUN_ORDER"')


def test_the_front_names_the_rule_that_put_each_file_ahead() -> None:
    """For the run record. The first rule naming a file wins; a file outside
    the run set is not in it; the remainder has no line."""
    _order, front = _order_block(
        "t/a.py\nt/b.py\nt/c.py\nt/d.py\nt/e.py", changed_tests="t/e.py\nt/zzz.py",
        coverage="t/d.py\nt/e.py", citations="t/c.py", readers="t/b.py\nt/c.py")
    assert front == ["changed_test\tt/e.py", "ran_changed_block\tt/d.py",
                     "cites_changed\tt/c.py", "reads_changed\tt/b.py"]
    assert _order_block("t/a.py\nt/b.py")[1] == []


def test_ordering_neither_adds_nor_drops_a_test() -> None:
    """A priority entry outside the run set stays out; a duplicate runs once."""
    order = _run_order("t/a.py\nt/b.py\nt/c.py", changed_tests="t/c.py\nt/zzz.py",
                       coverage="t/c.py\nt/not_selected.py")
    assert order == ["t/c.py", "t/a.py", "t/b.py"]


def test_with_nothing_to_prioritise_the_order_is_unchanged() -> None:
    assert _run_order("t/a.py\nt/b.py") == ["t/a.py", "t/b.py"]


def test_only_targeted_runs_use_the_rule() -> None:
    """A full run exists to see every failure, and a cut-short one must not be
    folded into the selection index as a complete picture."""
    text = SMART_TEST.read_text(encoding="utf-8")
    uses = [line.strip() for line in text.splitlines() if "FAIL_GRACE_ARGS[@]" in line]
    assert len(uses) == 2, uses
    assert all(line.startswith('run_pytest "$RUN_ORDER"') for line in uses), uses
    assert not [line for line in text.splitlines()
                if "FULL_SUITE_PYTEST_TARGETS" in line and "FAIL_GRACE" in line]


def test_the_per_pr_pytest_step_uses_the_rule() -> None:
    """Only the per-PR gate uses it: the cron suites exist to list every
    failure."""
    step = (REPO_ROOT / ".woodpecker" / "woodpecker.yml").read_text(encoding="utf-8")
    runs = [line for line in step.splitlines() if "--junit-xml" in line and "pytest" in line]
    assert len(runs) == 1, runs
    assert "-p pytest_fail_grace --fail-grace=15" in runs[0]
    assert 'PYTHONPATH="scripts/pytest_plugins" \\\n' in step
    # Woodpecker expands ${...} before the shell does, so a
    # ${PYTHONPATH:+:$PYTHONPATH} in the step reaches the shell as
    # ":$PYTHONPATH".
    code = [line for line in step.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "${PYTHONPATH" in line]
    for cron in ("full-suite.yml", "nightly.yml"):
        text = (REPO_ROOT / ".woodpecker" / cron).read_text(encoding="utf-8")
        assert "fail-grace" not in text, cron
