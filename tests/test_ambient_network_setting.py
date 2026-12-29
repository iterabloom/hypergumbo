# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether the run was told it has no network is not the tests' to inherit.

``HG_CI_NETWORK=none`` is how a pipeline step is told it has no network, and the
scripts act on it: ``git_net`` does not start git, ``scheduled-gate`` does not fetch.
The step that runs the tests is told too. Tests that inherited the setting ran their
scripts as "told no network" even against a remote on disk or a stand-in, and 46 of
them failed in a run with the setting and passed without it.

So the root ``conftest.py`` removes the variable before anything is collected, in the
process that starts the run and in every worker, and the forge harness leaves it out
of what it hands a script. A test about the setting sets it for itself.

The first two tests here are also run by the third in a pytest of their own, started
with the variable set: that is the check that a suite started with it does not see it.
And every workflow step that starts pytest sets it first, so the server's own runs are
that check for whichever tests they run.
"""
# covers: conftest.py
# covers: .woodpecker/woodpecker.yml
# covers: .woodpecker/full-suite.yml
# covers: .woodpecker/nightly.yml

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import _forge_github_harness as H
import pytest
import yaml

NAME = "HG_CI_NETWORK"
#: What this module saw when it was imported, which is when tests are collected.
AT_IMPORT = os.environ.get(NAME)
HERE = "tests/test_ambient_network_setting.py"


def test_the_setting_is_not_there_when_tests_are_collected() -> None:
    assert AT_IMPORT is None


def test_the_setting_is_not_there_when_a_test_runs() -> None:
    assert NAME not in os.environ


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["one-process", "two-workers"])
def test_a_suite_started_with_the_setting_does_not_see_it(workers: tuple[str, ...]) -> None:
    env = {**os.environ, NAME: "none", "SMART_TEST_ACTIVE": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "-q",
         *workers,
         f"{HERE}::test_the_setting_is_not_there_when_tests_are_collected",
         f"{HERE}::test_the_setting_is_not_there_when_a_test_runs"],
        cwd=H.REPO_ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-1000:]
    assert "2 passed" in done.stdout


STARTS_PYTEST = re.compile(r"^\s*(?:[A-Z_]+=\S+\s+)*pytest\s", re.M)
TOLD = "export HG_CI_NETWORK=none"


def _steps_that_start_pytest() -> dict[str, str]:
    """``{"<workflow>:<step>": its commands as one script}`` for every step of every
    workflow file whose commands start pytest."""
    found = {}
    for workflow in sorted((H.REPO_ROOT / ".woodpecker").glob("*.yml")):
        for step in yaml.safe_load(workflow.read_text()).get("steps", []):
            script = "\n".join(str(command) for command in step.get("commands", []))
            code = "\n".join(line for line in script.splitlines()
                             if not line.lstrip().startswith(("#", "echo")))
            if STARTS_PYTEST.search(code):
                found[f"{workflow.name}:{step['name']}"] = code
    return found


def test_every_step_that_starts_pytest_starts_it_with_the_setting() -> None:
    """The standing check that the suite passes with the setting in its environment:
    the per-PR pipeline and the scheduled suites tell the tests' own process it has no
    network before they start pytest, with the network up as well. A test that
    depends on the setting then fails on the server, not only in a run that has no
    network."""
    steps = _steps_that_start_pytest()
    assert {"woodpecker.yml:forge-arms", "woodpecker.yml:pytest"} <= set(steps), sorted(steps)
    assert len(steps) >= 5, sorted(steps)
    late = []
    for name, code in steps.items():
        first = STARTS_PYTEST.search(code)
        assert first is not None
        if TOLD not in code[:first.start()]:
            late.append(name)
    assert late == []


def test_a_harnessed_script_is_not_handed_the_setting(tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(NAME, "none")
    env, _logs = H._base_env(None, tmp_path, None)
    assert NAME not in env


def test_a_test_about_the_setting_gives_it_to_its_own_script(tmp_path: Path) -> None:
    repo = H.fake_repo(tmp_path, "https://github.com/test/repo.git")
    told, _ = H.run_lib(repo, 'git_net fetch origin dev; echo "rc=$?"', env={NAME: "none"})
    assert "rc=125" in told.stdout, told.stdout + told.stderr
    untold, _ = H.run_lib(repo, 'git_net fetch origin dev 2>/dev/null; echo "rc=$?"')
    assert "rc=125" not in untold.stdout and "rc=" in untold.stdout
