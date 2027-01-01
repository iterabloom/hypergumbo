# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/smart-test and its remote helper: when it asks, and what it makes of the answer.

``scripts/smart-test`` is run as a copy in a repository of its own (it refuses to run
from another repository's checkout), on one passing test, with a stand-in
``scripts/smart-test-remote`` beside it that records how it was called and answers what
the test says. What the helper itself does is ``tests/test_smart_test_remote.py``; the
last test here has the real helper under the real script.

What is pinned:

* only a clone whose own git configuration names a remote asks, and not with
  ``--local`` or in CI;
* what the helper is handed: the files a local run would leave its results in, the
  selection, and the pytest command smart-test would have run, with placeholders
  where the targets and the junit path go;
* 90 means the run is done here as ever, with its run record;
* a verdict from the helper is the run's verdict, pytest is not started here, and no
  run record is written;
* 91 (``--remote``, and it could not be done) runs nothing and fails.
"""
# covers: scripts/smart-test
# covers: scripts/smart-test-remote

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_smart_test_zero_collect import _environment, _fixture_repo

REPO_ROOT = Path(__file__).resolve().parent.parent


#: Stands in for ``scripts/smart-test-remote`` in a fixture repository: records how it
#: was called and answers what ``remote-answer`` beside it says.
STAND_IN_HELPER = r'''#!/usr/bin/env bash
here="$(cd "$(dirname "$0")" && pwd)"
printf '%s\n' "$*" >> "$here/remote-calls.log"
answer=$(cat "$here/remote-answer" 2>/dev/null || echo 90)
while [[ $# -gt 0 ]]; do
    case "$1" in
        --junit) junit="$2"; shift ;;
        --log) log="$2"; shift ;;
        --targets-file) cp "$2" "$here/remote-targets.seen" ;;
    esac
    shift
done
if [[ "$answer" == 0 || "$answer" == 1 || "$answer" == 3 ]]; then
    cat "$here/remote-junit.xml" > "$junit"
    cat "$here/remote-log.txt" > "$log"
fi
exit "$answer"
'''


@pytest.fixture
def wired(tmp_path: Path) -> Any:
    """A repository with a copy of smart-test, one passing test, and the stand-in
    helper; ``wired(*arguments, answer=..., configured=..., env=...)`` runs it."""
    repo = _fixture_repo(tmp_path, {"tests/test_one.py": "def test_one():\n    assert True\n",
                                    ".gitignore": ".ci/\n.coverage\n__pycache__/\n"})
    scripts = repo / "scripts"
    for name, text in (("smart-test-remote", STAND_IN_HELPER),
                       ("coverage-select", "#!/usr/bin/env bash\n"
                        "printf '%s\\n' \"$*\" >> \"$(dirname \"$0\")/select-calls.log\"\n"),
                       ("test-leaderboard", "#!/usr/bin/env bash\nexit 0\n")):
        (scripts / name).write_text(text)
        (scripts / name).chmod(0o755)
    (scripts / "remote-junit.xml").write_text(
        '<testsuites><testsuite tests="7" failures="0" errors="0" skipped="0">'
        + '<testcase classname="tests.test_one" name="test_there" time="0.1"/>' * 7
        + "</testsuite></testsuites>")
    (scripts / "remote-log.txt").write_text("a runner's log\n===== 7 passed in 1.00s =====\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "helpers"], check=True)

    def run(*arguments: str, answer: int = 90, configured: bool = True,
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        (scripts / "remote-answer").write_text(f"{answer}\n")
        for name in ("remote-calls.log", "select-calls.log"):
            (scripts / name).unlink(missing_ok=True)
        subprocess.run(["git", "-C", str(repo), "config", "--local", "--unset-all",
                        "smart-test.remote"], check=False)
        if configured:
            subprocess.run(["git", "-C", str(repo), "config", "--local", "smart-test.remote",
                            "the-runners"], check=True)
        return subprocess.run(
            ["bash", str(scripts / "smart-test"), "--no-select-shadow", "--no-select-union",
             "tests/test_one.py", *arguments], cwd=repo, capture_output=True, text=True,
            timeout=300, check=False, env={**_environment(tmp_path), **(env or {})})

    run.repo = repo                                                   # type: ignore[attr-defined]
    run.calls = lambda name="remote-calls.log": (                     # type: ignore[attr-defined]
        (scripts / name).read_text().splitlines() if (scripts / name).exists() else [])
    return run


def test_a_clone_that_names_a_remote_asks_and_runs_here_when_told_to(wired: Any) -> None:
    done = wired("-n0")
    assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout + done.stderr
    (call,) = wired.calls()
    assert call.startswith(f"run --repo-root {wired.repo} --mode auto --junit ")
    assert f" --coverage {wired.repo}/.coverage --targets-file " in call
    local = call.split(" -- ", 1)[1]
    assert local.startswith("env -u FORCE_COLOR -u COLORTERM PYTHONPATH=")
    assert " pytest @TARGETS@ --cov=" in local and " --junit-xml=@JUNIT@ " in local
    assert local.endswith(" tests/test_one.py -n0"), "the caller's own arguments, last"
    handed = Path(call.split(" --targets-file ", 1)[1].split(" ", 1)[0])
    assert handed.is_absolute() and not handed.exists() and wired.repo not in handed.parents, (
        "the list of targets is a temporary file outside the checkout, and is removed")
    assert [c for c in wired.calls("select-calls.log") if " run-record " in f" {c} "], (
        "a run here leaves its record as ever")


@pytest.mark.parametrize(("arguments", "configured", "env"), [
    (["-n0"], False, {}),
    (["-n0", "--local"], True, {}),
    (["-n0"], True, {"CI": "true"}),
])
def test_it_does_not_ask_without_a_remote_with_local_or_in_ci(
        wired: Any, arguments: list[str], configured: bool, env: dict[str, str]) -> None:
    done = wired(*arguments, configured=configured, env=env)
    assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout + done.stderr
    assert wired.calls() == []


def test_a_run_the_runners_did_is_reported_and_leaves_no_record(wired: Any) -> None:
    done = wired("-n0", answer=0)
    assert done.returncode == 0 and "7 passed" in done.stdout, done.stdout + done.stderr
    assert "1 passed" not in done.stdout, "pytest was not started here"
    assert not [c for c in wired.calls("select-calls.log") if " run-record " in f" {c} "]


def test_a_red_from_the_runners_is_a_red(wired: Any) -> None:
    (wired.repo / "scripts" / "remote-log.txt").write_text(
        "FAILED tests/test_one.py::test_there - boom\n===== 1 failed, 6 passed in 1.00s =====\n")
    done = wired("-n0", answer=1)
    assert done.returncode == 1 and "1 failed" in done.stdout, done.stdout + done.stderr


def test_a_run_the_helper_could_not_put_together_is_not_a_pass(wired: Any) -> None:
    """Its tests passed, and its coverage could not be combined: the verdict is the
    helper's, whatever the log's last line counts."""
    (wired.repo / "scripts" / "remote-log.txt").write_text(
        "ERROR: the shards' coverage data could not be combined: x\n"
        "===== 7 passed in 1.00s =====\n")
    done = wired("-n0", answer=3)
    assert done.returncode != 0, done.stdout + done.stderr


def test_remote_is_passed_on_and_its_refusal_runs_nothing(wired: Any) -> None:
    done = wired("-n0", "--remote", answer=91, configured=False)
    assert done.returncode == 1
    assert "No test ran: --remote was given, and the run could not be done on the runners" in done.stdout
    assert "1 passed" not in done.stdout
    assert " --mode remote " in wired.calls()[0]
    in_ci = wired("-n0", "--remote", env={"CI": "true"})
    assert in_ci.returncode == 1 and "remote runs are not available here" in in_ci.stdout
    assert wired.calls() == [] and "1 passed" not in in_ci.stdout


def test_the_real_helper_under_the_real_script_falls_back_and_says_why(
        wired: Any, tmp_path: Path) -> None:
    """The script and the helper as they ship: a large selection, a repository no runner
    watches, and so one line of reason and the run here."""
    scripts = wired.repo / "scripts"
    shutil.copy2(REPO_ROOT / "scripts" / "smart-test-remote", scripts / "smart-test-remote")
    for name in ("smart_test_remote.py", "run_forecast.py"):
        shutil.copy2(REPO_ROOT / "scripts" / "lib" / name, scripts / "lib")
    bare = tmp_path / "runners.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    notebook = tmp_path / "home" / "hypergumbo_lab_notebook"
    notebook.mkdir(parents=True)
    (notebook / "test_timings.json").write_text(json.dumps(
        {"tests/test_one.py::test_one": {"runs": [{"seconds": 1e6}]}}))
    for key, value in (("remoteId", "agent-a"), ("claimWait", "0.5"), ("poll", "0.1")):
        subprocess.run(["git", "-C", str(wired.repo), "config", "--local", f"smart-test.{key}",
                        value], check=True)
    (scripts / "remote-answer").write_text("90\n")
    subprocess.run(["git", "-C", str(wired.repo), "config", "--local", "smart-test.remote",
                    str(bare)], check=True)
    done = subprocess.run(
        ["bash", str(scripts / "smart-test"), "--no-select-shadow", "--no-select-union",
         "tests/test_one.py"], cwd=wired.repo, capture_output=True, text=True, timeout=300,
        check=False, env=_environment(tmp_path))
    assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout + done.stderr
    assert "smart-test: 1 test files, about " in done.stdout
    assert ("smart-test: run here, not on runners: no runner claimed a shard within 0 s"
            in done.stdout) or "within 1 s" in done.stdout
    refs = subprocess.run(["git", "-C", str(bare), "for-each-ref"], capture_output=True,
                          text=True, check=True).stdout
    assert refs == "", "nothing is left in the runners' repository"
    forced = subprocess.run(
        ["bash", str(scripts / "smart-test"), "--no-select-shadow", "--no-select-union",
         "tests/test_one.py", "--remote"], cwd=wired.repo, capture_output=True, text=True,
        timeout=300, check=False, env=_environment(tmp_path))
    assert forced.returncode == 1 and "No test ran: --remote was given" in forced.stdout
    assert "1 passed" not in forced.stdout
