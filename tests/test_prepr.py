# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/prepr``, the pre-PR run: its steps, its stops, its verdict.

Each case copies the script into a scratch git repository whose ``scripts/``
holds stand-ins for the tools prepr calls (smart-test, the checks, the
architecture generator). Every stand-in appends its name, arguments and the
three environment variables prepr sets for a step (the two of the per-package
step, and the final checks' PKGCOV_DIR) to a calls file, and exits 1 when its
command line matches ``FAIL_ON``. So a case reads which
steps ran, with what, and what the summary's last line (the verdict) says.

The stand-in smart-test writes ``.ci/affected-tests.txt`` on ``--manifest``
(so prepr has a manifest to commit) and, given a ``PYTHONPATH``, records
whether ``import numpy`` fails with the per-run CI stand-in's message.
"""
# covers: scripts/prepr
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

PREPR = Path(__file__).resolve().parent.parent / "scripts" / "prepr"
GATE_HELPER = PREPR.parent / "lib" / "test-gate.sh"

TOOLS = ("repin-line-citations", "generate-architecture", "check-claims-coverage",
         "check-self-claims", "check-io-allowlist", "check-package-coverage",
         "typed-self-map")

STUB = r'''#!/bin/bash
name=$(basename "$0")
line="$name $*"
echo "$line|PYTHONPATH=${PYTHONPATH:-}|COVERAGE_CORE=${COVERAGE_CORE:-}|PKGCOV_DIR=${PKGCOV_DIR:-}" >> "$CALLS"
if [ "$name" = smart-test ] && [ "${1:-}" = --manifest ]; then
  printf '# Mode: stub\npackages/hypergumbo-core/tests/test_a.py\ntests/test_b.py\n' > .ci/affected-tests.txt
fi
if [ "$name" = smart-test ] && [ -n "${PYTHONPATH:-}" ]; then
  python3 -c 'import numpy' 2>&1 | grep -q 'not installed in CI (stub)' && echo "numpy-blocked" >> "$CALLS"
fi
if [ "$name" = generate-architecture ]; then echo "generated 3 commit(s) ago"; fi
if [ "$name" = smart-test ] && [ $# -eq 0 ] && [ -n "${PASS_LINE:-}" ]; then echo "$PASS_LINE"; fi
if [ -n "${REFUSE_ON:-}" ] && echo "$line" | grep -qE -e "$REFUSE_ON"; then echo "stub: NOT RUN"; exit 2; fi
if [ -n "${FAIL_ON:-}" ] && echo "$line" | grep -qE -e "$FAIL_ON"; then echo "❌ stub red"; exit 1; fi
echo "✅ stub green"
'''


PYPROJECT = '''[project]
name = "hypergumbo"
version = "1.0.0"
dependencies = [
    "hypergumbo-core==1.0.0",
    "tree-sitter>=0.23",
]
'''


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout


def _repo(tmp_path: Path, *, src_change: bool = False, origin_dev: bool = True,
          change: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "prepr").write_text(PREPR.read_text())
    (repo / "scripts" / "lib" / "test-gate.sh").write_text(GATE_HELPER.read_text())
    for name in (*TOOLS, "smart-test"):
        stub = repo / "scripts" / name
        stub.write_text(STUB)
        stub.chmod(0o755)
    (repo / ".ci").mkdir()
    (repo / ".ci" / "affected-tests.txt").write_text("# Mode: old\n")
    gate = repo / "packages" / "hypergumbo-core" / "tests" / "test_call_anchor_gate.py"
    gate.parent.mkdir(parents=True)
    gate.write_text("")
    (repo / "packages" / "hypergumbo-core" / "src").mkdir()
    (repo / "packages" / "hypergumbo-core" / "src" / "a.py").write_text("A = 1\n")
    (repo / "README.md").write_text("x\n")
    (repo / "pyproject.toml").write_text(PYPROJECT)
    _git(repo, "init", "-q", "-b", "feature")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    if origin_dev:
        _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    changed = repo / ("packages/hypergumbo-core/src/a.py" if src_change else "README.md")
    changed.write_text("changed\n")
    for path, text in (change or {}).items():
        (repo / path).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    return repo


def _run(repo: Path, tmp_path: Path, *args: str, **env: str) -> tuple[int, list[str], list[str]]:
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    full_env = {k: v for k, v in os.environ.items()
                if not k.startswith("PREPR_") and k not in ("FAIL_ON", "REFUSE_ON", "PYTHONPATH")}
    full_env.update(CALLS=str(calls), **env)
    proc = subprocess.run(["bash", str(repo / "scripts" / "prepr"), *args], cwd=tmp_path,
                          env=full_env, capture_output=True, text=True, timeout=120)
    log = tmp_path / "logs" / "prepr.txt"
    summary = log.read_text().splitlines() if log.exists() else []
    return proc.returncode, summary, calls.read_text().splitlines()


def _ran(calls: list[str], prefix: str) -> list[str]:
    return [c.split("|")[0] for c in calls if c.startswith(prefix)]


def test_a_green_run_ends_done_and_commits_the_manifest(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, summary, calls = _run(repo, tmp_path, "logs", "small", "tests/test_x.py")
    assert summary, "no summary written"  # reach
    assert rc == 0, summary
    assert summary[-1].startswith("DONE"), summary
    assert _git(repo, "log", "-1", "--format=%s").strip() == "ci: test manifest for the small PR"
    quick = _ran(calls, "smart-test tests/test_x.py")
    assert len(quick) == 1 and "-n 3 --no-cov" in quick[0], calls
    for skipped in ("check-self-claims", "check-package-coverage"):
        assert not _ran(calls, skipped), calls
    assert any("final checks skipped" in line for line in summary)


def test_a_run_that_skipped_on_a_recorded_pass_says_so_in_the_summary(tmp_path: Path) -> None:
    """The test count on the step's line is then not the whole selection."""
    repo = _repo(tmp_path)
    line = "Pass cache skipped 250 of 260 test file(s): each passed in the run recorded at T"
    rc, summary, _calls = _run(repo, tmp_path, "logs", "small", PASS_LINE=line)
    assert rc == 0, summary
    step = next(i for i, text in enumerate(summary) if text.startswith("self-selected run rc=0"))
    assert summary[step + 1] == f"  {line}"


def test_a_run_that_skipped_nothing_adds_no_line(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, summary, _calls = _run(repo, tmp_path, "logs", "small")
    assert rc == 0, summary
    assert not any("Pass cache" in text for text in summary)
    step = next(i for i, text in enumerate(summary) if text.startswith("self-selected run rc=0"))
    assert not summary[step + 1].startswith("  ")


def test_a_src_change_adds_the_source_gates_to_the_quick_step(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path, src_change=True), tmp_path, "logs", "w")
    assert rc == 0, summary
    (quick,) = [c for c in _ran(calls, "smart-test") if "--no-cov" in c]
    assert "packages/hypergumbo-core/tests/test_call_anchor_gate.py" in quick
    assert "tests/test_check_allowlist_commands.py::test_live_tree_passes" in quick


def test_without_a_src_change_the_source_gates_stay_out(tmp_path: Path) -> None:
    """Control for the case above: the same repository, a README change."""
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w")
    assert rc == 0, summary
    (quick,) = [c for c in _ran(calls, "smart-test") if "--no-cov" in c]
    assert "test_call_anchor_gate" not in quick and "allowlist" not in quick


def test_with_no_merge_base_the_source_gates_run_and_it_says_so(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path, origin_dev=False), tmp_path, "logs", "w")
    assert rc == 0, summary
    (quick,) = [c for c in _ran(calls, "smart-test") if "--no-cov" in c]
    assert "test_call_anchor_gate" in quick
    assert any("no merge-base with origin/dev" in line for line in summary)


def test_a_red_quick_step_stops_the_run_there(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", "tests/test_x.py",
                              FAIL_ON="--no-cov")
    assert rc == 1
    assert summary[-1].startswith("STOP: quick tests"), summary
    assert len(_ran(calls, "smart-test")) == 1, calls  # no self-selected run, no manifest
    assert not _ran(calls, "generate-architecture")
    assert _git(repo, "rev-parse", "HEAD") == head


def test_a_red_step_nothing_depends_on_runs_on_and_ends_failed(tmp_path: Path) -> None:
    """Step 11, each package alone: a red directory does not stop the next one."""
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w",
                              FAIL_ON="^smart-test packages/hypergumbo-core/tests/test_a.py")
    assert rc == 1
    assert summary[-1].startswith("FAILED: 1 step(s)"), summary
    assert _ran(calls, "smart-test tests/test_b.py"), calls  # the run went on past the red
    assert _git(repo, "log", "-1", "--format=%s").strip() == "ci: test manifest for the w PR"




def test_the_final_checks_run_every_package_alone_then_the_unowned_tests(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1")
    assert rc == 0, summary
    names = [c.split("|")[0] for c in calls]
    pkgcov = names.index("check-package-coverage --serial")
    unowned = names.index("smart-test tests/ packages/hypergumbo/tests -n 3")
    assert names.index("smart-test --manifest") < pkgcov < unowned


def test_the_final_checks_keep_package_coverage_in_the_log_directory(tmp_path: Path) -> None:
    """WI-muman: check-package-coverage's data and logs went to fixed /tmp files."""
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1")
    assert rc == 0, summary
    (pkgcov,) = [c for c in calls if c.startswith("check-package-coverage")]
    assert pkgcov.endswith(f"|PKGCOV_DIR={tmp_path / 'logs' / 'pkgcov'}"), pkgcov


def test_red_package_coverage_stops_before_the_unowned_tests(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1",
                              FAIL_ON="^check-package-coverage")
    assert rc == 1
    assert summary[-1].startswith("STOP: package coverage"), summary
    assert not _ran(calls, "smart-test tests/ packages/hypergumbo/tests"), calls


def test_each_package_alone_runs_under_ci_stand_ins_kept_out_of_the_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 0, summary
    assert any(line.startswith("each-package-alone stage runs: the change adds an import")
               for line in summary), summary
    per_pkg = [c for c in calls if c.startswith("smart-test packages/hypergumbo-core/tests/test_a.py")]
    assert len(per_pkg) == 1, calls  # reach
    assert "COVERAGE_CORE=ctrace" in per_pkg[0]
    assert str(tmp_path / "logs" / "ci_stubs") in per_pkg[0]
    assert calls.count("numpy-blocked") == 2, calls  # core's tests and tests/
    assert _ran(calls, "smart-test tests/test_b.py"), calls
    assert "ci_stubs" not in _git(repo, "status", "--short", "--untracked-files=all")


def test_each_package_alone_keeps_the_callers_python_path_behind_the_stand_ins(
        tmp_path: Path) -> None:
    """In a linked worktree the caller's PYTHONPATH is what makes the tests import the
    worktree's source: replaced by the stand-ins, the step would test another checkout."""
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    pinned = str(tmp_path / "pinned-src")
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", PYTHONPATH=pinned)
    assert rc == 0, summary
    (per_pkg,) = [c for c in calls if c.startswith("smart-test packages/hypergumbo-core/tests/test_a.py")]
    assert f"PYTHONPATH={tmp_path / 'logs' / 'ci_stubs'}:{pinned}|" in per_pkg, per_pkg


@pytest.mark.parametrize("change", [
    {"pyproject.toml": PYPROJECT.replace('    "tree-sitter', '    "numpy>=1.26",\n    "tree-sitter')},
    {"requirements-dev.txt": "sentence-transformers==3.0\n"},
], ids=["pyproject", "a requirements file"])
def test_a_dependency_line_naming_a_library_ci_lacks_runs_each_package_alone(
        tmp_path: Path, change: dict[str, str]) -> None:
    rc, summary, calls = _run(_repo(tmp_path, change=change), tmp_path, "logs", "w")
    assert rc == 0, summary
    assert any(line.startswith("each-package-alone stage runs: the change touches a dependency line")
               for line in summary), summary
    assert any("COVERAGE_CORE=ctrace" in c for c in calls), calls


@pytest.mark.parametrize("line", ["import os, numpy", "import numpy.linalg as la",
                                  "from torch import nn", "    import sentence_transformers"])
def test_every_way_of_writing_such_an_import_runs_each_package_alone(
        tmp_path: Path, line: str) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": f"{line}\n"})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 0, summary
    assert any("COVERAGE_CORE=ctrace" in c for c in calls), (line, calls)


@pytest.mark.parametrize("change", [
    {},
    {"packages/hypergumbo-core/src/a.py": "import os\nNUMPY = 'import numpy'\n"},
    {"packages/hypergumbo-core/src/a.py": "import numpydoc\nfrom torchvision import x\n"},
    {"pyproject.toml": PYPROJECT.replace('version = "1.0.0"', 'version = "1.0.1"')
                                .replace("hypergumbo-core==1.0.0", "hypergumbo-core==1.0.1")
                                .replace("0.23", "0.24")},
], ids=["a readme", "source without such an import", "libraries with a longer name",
        "a version, an internal pin and a dependency CI installs"])
def test_each_package_alone_is_not_run_for_a_change_it_cannot_judge(
        tmp_path: Path, change: dict[str, str]) -> None:
    """Controls for the two cases above. The step costs ten to twenty minutes and tests
    two things: an import of a library CI lacks, and the Python 3.11 tracer."""
    rc, summary, calls = _run(_repo(tmp_path, change=change), tmp_path, "logs", "w")
    assert rc == 0, summary
    assert _ran(calls, "smart-test --manifest"), calls  # reach: the run got to its end
    assert not any("COVERAGE_CORE=ctrace" in c for c in calls), calls
    assert any(line.startswith("each-package-alone stage not run: not needed for this change")
               for line in summary), summary


def test_each_package_alone_can_be_turned_off(tmp_path: Path) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import torch\n"})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_PER_PACKAGE="0")
    assert rc == 0, summary
    assert not any("COVERAGE_CORE=ctrace" in c for c in calls), calls
    assert any("each-package-alone stage not run: off (PREPR_PER_PACKAGE=0)" in line
               for line in summary), summary


@pytest.mark.parametrize(("variable", "value", "says"), [
    ("PREPR_FINALS", "1", "PREPR_FINALS is not a switch of prepr"),
    ("PREPR_PER_PACKAGE", "1", "PREPR_PER_PACKAGE=1: the step is not switched on by hand. It runs when the change "
                               "adds an import of numpy, torch or sentence_transformers or touches a dependency "
                               "line naming one of them"),
    ("PREPR_FINAL", "yes", "PREPR_FINAL=yes: the value is 0 or 1"),
    ("PREPR_SELF_CLAIMS", "true", "PREPR_SELF_CLAIMS=true: the value is 0 or 1"),
    ("PREPR_START_WAIT", "0", "PREPR_START_WAIT=0: a positive whole number of seconds"),
    ("PREPR_START_WAIT", "20m", "PREPR_START_WAIT=20m: a positive whole number of seconds"),
])
def test_a_switch_prepr_does_not_know_is_refused_before_any_step(
        tmp_path: Path, variable: str, value: str, says: str) -> None:
    """A mistyped switch used to be ignored, and one set for a change it is not for cost
    its whole run time before anyone could tell."""
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", **{variable: value})
    assert rc == 2
    assert summary and summary[-1].startswith("REFUSED: ") and says in summary[-1], summary
    assert not calls, "a step ran before the refusal"


def _worktree(repo: Path, tmp_path: Path, *, predates_the_gate: bool = False) -> Path:
    """A linked worktree; ``predates_the_gate``: its scripts have no test gate (a branch cut
    before it), so its runs take no lock and only their pid file says they are going."""
    other = tmp_path / "other-worktree"
    _git(repo, "worktree", "add", "-q", str(other), "-b", "other")
    (other / ".ci").mkdir(exist_ok=True)
    if predates_the_gate:
        (other / "scripts" / "lib" / "test-gate.sh").unlink()
    return other


def _sleeper(*named: str) -> subprocess.Popen[bytes]:
    """A live process whose command line carries ``named`` as its last arguments."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", *named])


@pytest.mark.parametrize("script", ["scripts/smart-test", "scripts/typed-self-map"])
def test_a_run_in_a_worktree_whose_scripts_predate_the_gate_holds_the_start(
        tmp_path: Path, script: str) -> None:
    """Such a run takes no lock; its pid file is read, and the start waits for it, then
    refuses at its bound (tests/test_prepr_gate.py has the runs that take the lock)."""
    repo = _repo(tmp_path)
    other = _worktree(repo, tmp_path, predates_the_gate=True)
    running = _sleeper(script)
    try:
        (other / ".ci" / ".smart-test.lock.pid").write_text(f"{running.pid}\n")
        rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_START_WAIT="1")
    finally:
        running.kill()
        running.wait()
    assert rc == 2
    assert len(summary) == 2 and summary[0].startswith("WAITING to start since "), summary
    assert summary[-1].startswith("REFUSED: after 1 s these runs are still going: "), summary
    assert str(other) in summary[-1] and f"pid {running.pid}" in summary[-1]
    assert not calls, "a step ran beside another worktree's test run"


def test_a_pid_file_naming_some_other_live_process_does_not_hold_the_start(
        tmp_path: Path) -> None:
    """A killed run leaves its pid file, and the number is given to another process. A
    stale file must never hold a run back."""
    repo = _repo(tmp_path)
    other = _worktree(repo, tmp_path, predates_the_gate=True)
    unrelated = _sleeper()
    try:
        (other / ".ci" / ".smart-test.lock.pid").write_text(f"{unrelated.pid}\n")
        rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_START_WAIT="1")
    finally:
        unrelated.kill()
        unrelated.wait()
    assert rc == 0 and calls, summary
    assert summary[0].startswith("branch "), "it did not wait"


def test_a_pid_file_of_a_worktree_with_the_gate_is_not_read(tmp_path: Path) -> None:
    """A run of such a worktree that is queued behind this one keeps its pid file (it holds
    its checkout lock while it waits): read, the two would wait for each other until the
    bound. Its live runs hold the gate's runs lock instead."""
    repo = _repo(tmp_path)
    other = _worktree(repo, tmp_path)
    running = _sleeper("scripts/smart-test")
    try:
        (other / ".ci" / ".smart-test.lock.pid").write_text(f"{running.pid}\nwaiting {repo}\n")
        rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_START_WAIT="1")
    finally:
        running.kill()
        running.wait()
    assert rc == 0 and calls and summary[0].startswith("branch "), summary


def test_a_test_run_that_ended_a_minute_ago_does_not_hold_the_start(tmp_path: Path) -> None:
    """The ten-minute window of the output log is gone: what is going holds a lock."""
    repo = _repo(tmp_path)
    for predates in (False, True):
        other = _worktree(repo, tmp_path, predates_the_gate=predates)
        (other / ".ci" / "pytest-output.log").write_text("x\n")
        rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_START_WAIT="1")
        assert rc != 2 and calls and summary[0].startswith("branch "), summary
        _git(repo, "worktree", "remove", "--force", str(other))
        _git(repo, "branch", "-D", "other")


def test_a_refusal_keeps_the_summary_of_the_run_before_it(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, first, _calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 0 and first[-1].startswith("DONE"), first
    rc, summary, _calls = _run(repo, tmp_path, "logs", "w", PREPR_FINALS="1")
    assert rc == 2
    assert summary[:-1] == first and summary[-1].startswith("REFUSED: "), summary


def test_a_run_that_starts_writes_its_summary_afresh(tmp_path: Path) -> None:
    """Control for the case above: only a refusal adds to what is there."""
    repo = _repo(tmp_path)
    _run(repo, tmp_path, "logs", "w")
    _rc, summary, _calls = _run(repo, tmp_path, "logs", "w")
    assert [line.startswith("branch ") for line in summary].count(True) == 1, summary
    assert summary[0].startswith("branch "), summary


def test_a_log_directory_inside_the_repository_is_refused_unless_git_ignores_it(
        tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    inside = repo / "prepr-logs"
    proc = subprocess.run(["bash", str(repo / "scripts" / "prepr"), str(inside), "w"],
                          capture_output=True, text=True, env={**os.environ, "CALLS": os.devnull})
    assert proc.returncode == 2 and "inside the repository" in proc.stderr, proc.stderr
    assert not inside.exists(), "the refused directory was created in the tree"
    (repo / ".git" / "info" / "exclude").write_text("prepr-logs/\n")
    rc, summary, calls = _run(repo, tmp_path, str(inside), "w")
    assert calls, "an ignored log directory is refused too"
    assert rc == 0, (inside / "prepr.txt").read_text()


def test_a_function_nothing_else_in_production_names_runs_the_typed_self_map(
        tmp_path: Path) -> None:
    """The commonest way the scheduled reachability gate goes red: a function only tests
    call. The run asks the gate itself, without PREPR_FINAL."""
    lonely = "def used():\n    return 1\n\n\nasync def lonely():\n    return used()\n"
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": lonely})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 0, summary
    assert _ran(calls, "typed-self-map"), calls
    (why,) = [line for line in summary if line.startswith("typed self-map runs: ")]
    assert why.endswith("names: lonely"), why
    assert not _ran(calls, "check-package-coverage"), "the final checks came with it"


@pytest.mark.parametrize("source", [
    "def used():\n    return 1\n\n\nX = used()\n",
    "class A:\n    def __repr__(self):\n        return 'a'\n",
], ids=["a function the source also calls", "a dunder method"])
def test_a_function_named_elsewhere_does_not_run_the_typed_self_map(
        tmp_path: Path, source: str) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": source})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 0, summary
    assert _ran(calls, "smart-test --manifest"), calls  # reach
    assert not _ran(calls, "typed-self-map"), calls


def test_a_typed_self_map_that_did_not_run_stops_and_says_it_did_not_run(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1",
                              REFUSE_ON="^typed-self-map")
    assert rc == 1
    assert summary[-1].startswith("STOP: the typed self-map did not run"), summary
    assert any(line.startswith("typed self-map rc=2") and "NOT RUN" in line for line in summary)


def test_the_final_checks_run_the_typed_self_map_before_the_self_selected_run(
        tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1")
    assert rc == 0, summary
    names = [c.split("|")[0].strip() for c in calls]
    selfmap = names.index(f"typed-self-map --log-dir {tmp_path / 'logs' / 'selfmap'}")
    quick = next(i for i, n in enumerate(names) if n.startswith("smart-test") and "--no-cov" in n)
    assert quick < selfmap < names.index("smart-test"), names
    assert any(line.startswith("typed self-map rc=0") and "stub green" in line
               for line in summary), summary
    assert "typed self-map runs: PREPR_FINAL=1" in summary


def test_a_red_typed_self_map_stops_before_the_self_selected_run(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_FINAL="1",
                              FAIL_ON="^typed-self-map")
    assert rc == 1
    assert summary[-1].startswith("STOP: typed self-map"), summary
    names = [c.split("|")[0].strip() for c in calls]
    assert any(n.startswith("smart-test") and "--no-cov" in n for n in names), calls  # reach
    assert "smart-test" not in names, calls  # the self-selected run has no arguments
    assert _git(repo, "rev-parse", "HEAD") == head


def test_without_the_final_checks_the_typed_self_map_is_not_run_and_it_says_so(
        tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w")
    assert rc == 0, summary
    assert not _ran(calls, "typed-self-map"), calls
    assert any(line.startswith("typed self-map skipped") and "scheduled suite" in line
               for line in summary), summary


def test_the_long_steps_record_the_load_they_started_under(tmp_path: Path) -> None:
    rc, summary, _calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1")
    assert rc == 0, summary
    for step in ("self-selected run starting", "final checks starting"):
        assert any(line.startswith(step) and " load " in line for line in summary), (step, summary)


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_states_the_verdicts_and_the_final_check_rule(flag: str) -> None:
    proc = subprocess.run(["bash", str(PREPR), flag], capture_output=True, text=True)
    assert proc.returncode == 0
    for phrase in ("DONE", "STOP", "FAILED", "REFUSED", "THE FINAL CHECKS", "smart-test --full",
                   "PREPR_FINAL=1", "typed self-map", "WHAT WAITS FOR A PRE-PR RUN",
                   "ITS START WAITS", "NOT COVERED", "Another pre-PR run of this repository",
                   "PREPR_START_WAIT", "exit 75", "in the background", "hypergumbo-test-gate/",
                   "no variable opens it", "--manifest with test files or --background",
                   "a lock on the gate's files taken by hand",
                   "--manifest` with no test file and no --background",
                   "it takes no lock of its own", "every other GIT_* variable",
                   "WAITING to start since", "holds a tab or a newline"):
        assert phrase in " ".join(proc.stdout.split()), phrase
    assert "set -u" not in proc.stdout


@pytest.mark.parametrize("char", ["\t", "\n"], ids=["tab", "newline"])
def test_a_checkout_whose_path_holds_a_tab_or_newline_is_refused(tmp_path: Path, char: str) -> None:
    """The gate's holder lookup reads /proc line by line and tab-separated: in such a path the
    run's own steps would wait for it."""
    where = tmp_path / f"a{char}b"
    where.mkdir()
    repo = _repo(where)
    rc, summary, calls = _run(repo, where, "logs", "w")
    assert rc == 2 and not calls, summary
    assert summary[-1].startswith("REFUSED: the checkout's path holds a tab or a newline"), summary


def test_missing_arguments_print_usage_and_exit_2() -> None:
    proc = subprocess.run(["bash", str(PREPR), "only-one"], capture_output=True, text=True)
    assert proc.returncode == 2
    assert "usage: scripts/prepr" in proc.stderr


def test_without_its_gate_helper_it_refuses_before_any_step(tmp_path: Path) -> None:
    """The helper is what makes other worktrees wait: a copy of prepr without it would run
    with nothing held off, and say nothing."""
    repo = _repo(tmp_path)
    (repo / "scripts" / "lib" / "test-gate.sh").unlink()
    rc, summary, calls = _run(repo, tmp_path, "logs", "w")
    assert rc == 2 and not calls
    assert summary[-1] == ("REFUSED: scripts/lib/test-gate.sh is missing: without it nothing "
                           "waits for this run"), summary


# ---------------------------------------------------------------------------------------
# The order: the cheap checks that stop a run come before the long steps (WI-jufat: a
# two-minute claims check stopped a run 61 minutes in).

def _names(calls: list[str]) -> list[str]:
    return [c.split("|")[0].strip() for c in calls]


def test_the_steps_run_in_the_order_the_help_states(tmp_path: Path) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", "tests/test_x.py",
                              PREPR_FINAL="1", PREPR_SELF_CLAIMS="1")
    assert rc == 0, summary
    names = _names(calls)

    def first(prefix: str) -> int:
        return next(i for i, name in enumerate(names) if name.startswith(prefix))

    order = [first("repin-line-citations"), first("smart-test tests/test_x.py"),
             first("check-io-allowlist"), first("check-claims-coverage"),
             first("check-self-claims"), first("typed-self-map"), names.index("smart-test"),
             first("generate-architecture"), names.index("smart-test --manifest"),
             first("check-package-coverage"),
             names.index("smart-test tests/ packages/hypergumbo/tests -n 3"),
             next(i for i, c in enumerate(calls) if "COVERAGE_CORE=ctrace" in c)]
    assert order == sorted(order), names


@pytest.mark.parametrize(("red", "says"), [("^check-io-allowlist", "STOP: io allowlist"),
                                           ("^check-claims-coverage", "STOP: claims coverage")])
def test_a_red_cheap_check_stops_the_run_before_the_long_steps(
        tmp_path: Path, red: str, says: str) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1",
                              PREPR_SELF_CLAIMS="1", FAIL_ON=red)
    assert rc == 1
    assert summary[-1].startswith(says), summary
    assert _ran(calls, red.lstrip("^")), calls  # reach
    for long_step in ("check-self-claims", "typed-self-map", "check-package-coverage"):
        assert not _ran(calls, long_step), calls
    assert "smart-test" not in _names(calls), calls  # no self-selected run


# ---------------------------------------------------------------------------------------
# The verdict's parenthesis.

def test_a_done_names_each_optional_step_that_did_not_run_and_why(tmp_path: Path) -> None:
    """A dropped PREPR_FINAL ended in a plain DONE on a run with no typed self-map and no
    final checks (WI-jufat, 2026-12-07)."""
    rc, summary, _calls = _run(_repo(tmp_path), tmp_path, "logs", "w")
    assert rc == 0, summary
    verdict = summary[-1]
    assert verdict.startswith("DONE "), verdict
    assert verdict.count("(") == 1 and verdict.endswith(")"), verdict
    for said in ("typed self-map: switch off and the change adds no function only tests name, "
                 "PREPR_FINAL=1 runs it",
                 "self-claims: switch off, PREPR_SELF_CLAIMS=1 runs it",
                 "final checks: switch off, PREPR_FINAL=1 runs them",
                 "each package alone: decided from the change"):
        assert said in verdict, (said, verdict)


def test_a_done_with_every_optional_step_says_so(tmp_path: Path) -> None:
    """Control for the case above."""
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    rc, summary, _calls = _run(repo, tmp_path, "logs", "w", PREPR_FINAL="1",
                               PREPR_SELF_CLAIMS="1")
    assert rc == 0, summary
    assert re.fullmatch(r"DONE \d\d:\d\d:\d\dZ \(every optional step ran\)", summary[-1]), summary


def test_a_switch_turned_off_is_named_as_such(tmp_path: Path) -> None:
    repo = _repo(tmp_path, change={"packages/hypergumbo-core/src/a.py": "import numpy\n"})
    rc, summary, _calls = _run(repo, tmp_path, "logs", "w", PREPR_PER_PACKAGE="0")
    assert rc == 0, summary
    assert "each package alone: switch off, PREPR_PER_PACKAGE=0" in summary[-1], summary
