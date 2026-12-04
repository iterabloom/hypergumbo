# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/prepr``, the pre-PR run: its steps, its stops, its verdict.

Each case copies the script into a scratch git repository whose ``scripts/``
holds stand-ins for the tools prepr calls (smart-test, the checks, the
architecture generator). Every stand-in appends its name, arguments and the
two environment variables the per-package step sets to a calls file, and
exits 1 when its command line matches ``FAIL_ON``. So a case reads which
steps ran, with what, and what the summary's last line (the verdict) says.

The stand-in smart-test writes ``.ci/affected-tests.txt`` on ``--manifest``
(so prepr has a manifest to commit) and, given a ``PYTHONPATH``, records
whether ``import numpy`` fails with the per-run CI stand-in's message.
"""
# covers: scripts/prepr
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

PREPR = Path(__file__).resolve().parent.parent / "scripts" / "prepr"

TOOLS = ("repin-line-citations", "generate-architecture", "check-claims-coverage",
         "check-self-claims", "check-io-allowlist", "check-package-coverage")

STUB = r'''#!/bin/bash
name=$(basename "$0")
line="$name $*"
echo "$line|PYTHONPATH=${PYTHONPATH:-}|COVERAGE_CORE=${COVERAGE_CORE:-}" >> "$CALLS"
if [ "$name" = smart-test ] && [ "${1:-}" = --manifest ]; then
  printf '# Mode: stub\npackages/hypergumbo-core/tests/test_a.py\ntests/test_b.py\n' > .ci/affected-tests.txt
fi
if [ "$name" = smart-test ] && [ -n "${PYTHONPATH:-}" ]; then
  python3 -c 'import numpy' 2>&1 | grep -q 'not installed in CI (stub)' && echo "numpy-blocked" >> "$CALLS"
fi
if [ "$name" = generate-architecture ]; then echo "generated 3 commit(s) ago"; fi
if [ "$name" = smart-test ] && [ $# -eq 0 ] && [ -n "${PASS_LINE:-}" ]; then echo "$PASS_LINE"; fi
if [ -n "${FAIL_ON:-}" ] && echo "$line" | grep -qE -e "$FAIL_ON"; then echo "❌ stub red"; exit 1; fi
echo "✅ stub green"
'''


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout


def _repo(tmp_path: Path, *, src_change: bool = False, origin_dev: bool = True) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "prepr").write_text(PREPR.read_text())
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
    _git(repo, "init", "-q", "-b", "feature")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    if origin_dev:
        _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    changed = repo / ("packages/hypergumbo-core/src/a.py" if src_change else "README.md")
    changed.write_text("changed\n")
    _git(repo, "commit", "-q", "-am", "change")
    return repo


def _run(repo: Path, tmp_path: Path, *args: str, **env: str) -> tuple[int, list[str], list[str]]:
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    full_env = {k: v for k, v in os.environ.items()
                if not k.startswith("PREPR_") and k not in ("FAIL_ON", "PYTHONPATH")}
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
    repo = _repo(tmp_path)
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", FAIL_ON="^check-io-allowlist")
    assert rc == 1
    assert summary[-1].startswith("FAILED: 1 step(s)"), summary
    assert _ran(calls, "smart-test --manifest"), calls  # the run went on past the red
    assert _git(repo, "log", "-1", "--format=%s").strip() == "ci: test manifest for the w PR"


def test_the_final_checks_run_every_package_alone_then_the_unowned_tests(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1")
    assert rc == 0, summary
    names = [c.split("|")[0] for c in calls]
    pkgcov = names.index("check-package-coverage --serial")
    unowned = names.index("smart-test tests/ packages/hypergumbo/tests -n 3")
    assert names.index("smart-test --manifest") < pkgcov < unowned


def test_red_package_coverage_stops_before_the_unowned_tests(tmp_path: Path) -> None:
    rc, summary, calls = _run(_repo(tmp_path), tmp_path, "logs", "w", PREPR_FINAL="1",
                              FAIL_ON="^check-package-coverage")
    assert rc == 1
    assert summary[-1].startswith("STOP: package coverage"), summary
    assert not _ran(calls, "smart-test tests/ packages/hypergumbo/tests"), calls


def test_each_package_alone_runs_under_ci_stand_ins_kept_out_of_the_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, summary, calls = _run(repo, tmp_path, "logs", "w", PREPR_PER_PACKAGE="1")
    assert rc == 0, summary
    per_pkg = [c for c in calls if c.startswith("smart-test packages/hypergumbo-core/tests/test_a.py")]
    assert len(per_pkg) == 1, calls  # reach
    assert "COVERAGE_CORE=ctrace" in per_pkg[0]
    assert str(tmp_path / "logs" / "ci_stubs") in per_pkg[0]
    assert calls.count("numpy-blocked") == 2, calls  # core's tests and tests/
    assert _ran(calls, "smart-test tests/test_b.py"), calls
    assert "ci_stubs" not in _git(repo, "status", "--short", "--untracked-files=all")


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_states_the_verdicts_and_the_final_check_rule(flag: str) -> None:
    proc = subprocess.run(["bash", str(PREPR), flag], capture_output=True, text=True)
    assert proc.returncode == 0
    for phrase in ("DONE", "STOP", "FAILED", "THE FINAL CHECKS", "smart-test --full",
                   "PREPR_FINAL=1"):
        assert phrase in proc.stdout, phrase
    assert "set -u" not in proc.stdout


def test_missing_arguments_print_usage_and_exit_2() -> None:
    proc = subprocess.run(["bash", str(PREPR), "only-one"], capture_output=True, text=True)
    assert proc.returncode == 2
    assert "usage: scripts/prepr" in proc.stderr
