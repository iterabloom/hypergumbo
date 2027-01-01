# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--run-outcome``: what a pytest run was asked to run, and how it ended.

The junit report lists the tests that REPORTED. It cannot say that a test file
ran completely: a run stopped early, a ``-k`` filter, a deselecting plugin and
a crashed worker each leave a file whose reported tests all passed and whose
other tests never ran. The plugin writes down what the report lacks: the tests
that were to run, the tests deselected, why the run stopped if it did, and how
many workers died.

Each test runs pytest on a throwaway project in a subprocess, with and without
pytest-xdist: the controller of an xdist run collects nothing itself and
learns of a deselection only from its workers.
"""

# covers: scripts/pytest_plugins/pytest_run_outcome.py
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "scripts" / "pytest_plugins"

_PROJECT = {
    "test_a.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
    "test_b.py": "import pytest\n\n@pytest.mark.parametrize('i', range(3))\ndef test_p(i):\n    pass\n",
}
_ALL = ["test_a.py::test_one", "test_a.py::test_two",
        "test_b.py::test_p[0]", "test_b.py::test_p[1]", "test_b.py::test_p[2]"]

#: A skip in setup and an expected failure: both are reports.
_SKIPS = {
    "test_s.py": (
        "import pytest\n\n@pytest.mark.skip\ndef test_skipped():\n    pass\n\n"
        "@pytest.mark.xfail\ndef test_known():\n    assert False\n\n"
        "@pytest.fixture\ndef broken():\n    raise RuntimeError('setup')\n\n"
        "def test_setup_error(broken):\n    pass\n"
    ),
}


def _run(tmp_path: Path, *args: str, files: dict | None = None,
         plugins: tuple[str, ...] = ()) -> tuple[subprocess.CompletedProcess, dict | None]:
    for name, text in (files or _PROJECT).items():
        (tmp_path / name).write_text(text)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))}
    env["PYTHONPATH"] = str(PLUGIN_DIR)
    out = tmp_path / "outcome.json"
    loaded = [flag for name in ("pytest_run_outcome", *plugins) for flag in ("-p", name)]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", *loaded,
         "-o", "addopts=", "-p", "no:cacheprovider", "-q", "--rootdir", str(tmp_path),
         f"--run-outcome={out}", *args, str(tmp_path)],
        capture_output=True, text=True, cwd=tmp_path, env=env)
    return done, json.loads(out.read_text()) if out.exists() else None


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_whole_run_names_every_test_and_no_stop(tmp_path: Path, workers: str) -> None:
    done, outcome = _run(tmp_path, "-n", workers)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outcome is not None
    assert outcome["to_run"] == len(_ALL)
    assert outcome["not_reported"] == []
    assert outcome["deselected"] == []
    assert outcome["stopped"] is None
    assert outcome["crashed_workers"] == 0


@pytest.mark.parametrize("workers", ["0", "2"])
def test_the_steps_around_the_tests_are_timed(tmp_path: Path, workers: str) -> None:
    _done, outcome = _run(tmp_path, "-n", workers)
    assert outcome is not None
    points = [outcome["workers_s"] or 0.0, *(outcome[k] for k in ("collected_s", "last_report_s", "session_s"))]
    assert points == sorted(points)
    assert points[1] > 0 or workers == "0", "a tiny run without workers collects at once"
    assert (outcome["workers_s"] is None) == (workers == "0")


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_filter_is_recorded_as_deselection(tmp_path: Path, workers: str) -> None:
    """``-k`` removes tests after collection; the junit report shows no trace."""
    done, outcome = _run(tmp_path, "-n", workers, "-k", "not two")
    assert done.returncode == 0, done.stdout + done.stderr
    assert outcome is not None
    assert outcome["deselected"] == ["test_a.py::test_two"]
    assert outcome["to_run"] == 4
    assert outcome["not_reported"] == [], "a deselected test was never to run"
    assert outcome["stopped"] is None


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_run_the_early_stop_ended_says_so(tmp_path: Path, workers: str) -> None:
    """The early stop puts the exit status back to 1 (tests failed), so the
    status cannot tell a stopped run from a complete red one."""
    files = {
        "test_a_first.py": "def test_bad():\n    assert False\n",
        "test_b_slow.py": (
            "import time\nimport pytest\n\n"
            "@pytest.mark.parametrize('i', range(40))\n"
            "def test_slow(i):\n    time.sleep(0.1)\n"
        ),
    }
    done, outcome = _run(tmp_path, "-n", workers, "--fail-grace=0.5", files=files,
                         plugins=("pytest_fail_grace",))
    assert done.returncode == 1, done.stdout + done.stderr
    assert outcome is not None
    assert outcome["stopped"] and "fail-grace" in outcome["stopped"]
    assert outcome["to_run"] == 41, "what was to run, not what ran"
    assert outcome["not_reported"], "the tests the stop cut off"
    assert all(name.startswith("test_b_slow.py::test_slow[") for name in outcome["not_reported"])


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_stopped_run_still_names_what_was_deselected(tmp_path: Path, workers: str) -> None:
    """A stop the session makes itself still closes its workers in the
    orderly way, so what they deselected reaches the controller. Were it
    lost, a file whose deselected tests never ran would read as having run
    whole. (An interrupt from OUTSIDE does not close them so; a record of
    such a run is not used: ``pass_cache.refusal``.)"""
    files = {
        "test_a_first.py": "def test_bad():\n    assert False\n\ndef test_left_out():\n    pass\n",
        "test_b_slow.py": (
            "import time\nimport pytest\n\n"
            "@pytest.mark.parametrize('i', range(40))\n"
            "def test_slow(i):\n    time.sleep(0.1)\n"
        ),
    }
    done, outcome = _run(tmp_path, "-n", workers, "--fail-grace=0.5", "-k", "not left_out",
                         files=files, plugins=("pytest_fail_grace",))
    assert done.returncode == 1, done.stdout + done.stderr
    assert outcome is not None and outcome["stopped"]
    assert outcome["deselected"] == ["test_a_first.py::test_left_out"]


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_red_run_that_went_to_the_end_did_not_stop(tmp_path: Path, workers: str) -> None:
    """The control for the stop: a failure alone is not one."""
    files = {"test_a.py": "def test_bad():\n    assert False\n\ndef test_ok():\n    pass\n"}
    done, outcome = _run(tmp_path, "-n", workers, files=files)
    assert done.returncode == 1
    assert outcome is not None
    assert outcome["stopped"] is None
    assert outcome["to_run"] == 2
    assert outcome["not_reported"] == [], "a failed test reported"


@pytest.mark.parametrize("workers", ["0", "2"])
def test_each_failure_is_timed_from_the_start_of_the_session(tmp_path: Path, workers: str) -> None:
    """When the failures come is what an order for the run is judged on. A
    test that fails in its body and one that fails in setup are both timed,
    once each; a pass, a skip and an expected failure are not."""
    files = {
        "test_a.py": "def test_bad():\n    assert False\n\ndef test_ok():\n    pass\n",
        "test_b.py": (
            "import time\nimport pytest\n\n"
            "@pytest.fixture\ndef broken():\n    time.sleep(0.6)\n    raise RuntimeError('setup')\n\n"
            "def test_late(broken):\n    pass\n\n"
            "@pytest.fixture\ndef twice():\n    yield\n    time.sleep(0.6)\n    raise RuntimeError('down')\n\n"
            "def test_two_phases(twice):\n    assert False\n\n"
            "@pytest.mark.skip\ndef test_skipped():\n    pass\n\n"
            "@pytest.mark.xfail\ndef test_known():\n    assert False\n"
        ),
    }
    done, outcome = _run(tmp_path, "-n", workers, files=files)
    assert done.returncode == 1, done.stdout + done.stderr
    assert outcome is not None
    timed = outcome["failed_after_s"]
    assert sorted(timed) == ["test_a.py::test_bad", "test_b.py::test_late",
                             "test_b.py::test_two_phases"]
    assert 0 <= timed["test_a.py::test_bad"] <= outcome["session_s"]
    assert 0.6 <= timed["test_b.py::test_late"] <= outcome["session_s"]
    # Failed in its body, then 0.6 s later in teardown: the FIRST is its time.
    assert timed["test_b.py::test_two_phases"] <= outcome["session_s"] - 0.5


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_file_that_does_not_import_is_a_timed_failure(tmp_path: Path, workers: str) -> None:
    """It has no test to report. Left untimed, a red run whose only failure
    is a broken test file would read as "timed, and nothing failed"."""
    files = {"test_broken.py": "import no_such_module_anywhere\n",
             "test_ok.py": "def test_ok():\n    pass\n"}
    done, outcome = _run(tmp_path, "-n", workers, files=files)
    assert done.returncode != 0
    assert outcome is not None
    assert list(outcome["failed_after_s"]) == ["test_broken.py"]


def test_a_green_run_timed_no_failure(tmp_path: Path) -> None:
    done, outcome = _run(tmp_path, "-n", "0")
    assert done.returncode == 0 and outcome is not None
    assert outcome["failed_after_s"] == {} and outcome["session_s"] >= 0


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_count_stop_is_a_stop(tmp_path: Path, workers: str) -> None:
    """``-x`` is a pass-through argument a caller may give."""
    files = {
        "test_a.py": "def test_bad():\n    assert False\n",
        "test_b.py": (
            "import time\nimport pytest\n\n"
            "@pytest.mark.parametrize('i', range(30))\n"
            "def test_slow(i):\n    time.sleep(0.1)\n"
        ),
    }
    done, outcome = _run(tmp_path, "-n", workers, "-x", files=files)
    assert done.returncode != 0
    assert outcome is not None
    assert outcome["stopped"] and "stopping after 1 failure" in outcome["stopped"], outcome


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_skip_an_expected_failure_and_a_setup_error_all_reported(
        tmp_path: Path, workers: str) -> None:
    """None of the three has a passing "call" report; each still ran its course."""
    _done, outcome = _run(tmp_path, "-n", workers, files=_SKIPS)
    assert outcome is not None
    assert (outcome["to_run"], outcome["not_reported"]) == (3, [])


def test_a_worker_that_dies_is_counted(tmp_path: Path) -> None:
    """Its coverage is lost and its earlier tests still read as passed."""
    files = {
        "test_a.py": "import os\n\ndef test_dies():\n    os._exit(3)\n",
        "test_b.py": "def test_ok():\n    pass\n",
    }
    done, outcome = _run(tmp_path, "-n", "2", files=files)
    assert done.returncode != 0
    assert outcome is not None
    assert outcome["crashed_workers"] >= 1
    assert outcome["not_reported"] == [], "the test it died in is reported as failed"


def test_a_file_that_does_not_import_leaves_the_rest_named(tmp_path: Path) -> None:
    """A collection error is pytest's to report; what did collect is still named."""
    files = {"test_a.py": "import nothing_of_this_name\n", "test_b.py": "def test_ok():\n    pass\n"}
    done, outcome = _run(tmp_path, "-n", "0", "--continue-on-collection-errors", files=files)
    assert done.returncode != 0
    assert outcome is not None
    assert (outcome["to_run"], outcome["not_reported"]) == (1, [])


def test_without_the_option_nothing_is_written(tmp_path: Path) -> None:
    for name, text in _PROJECT.items():
        (tmp_path / name).write_text(text)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))}
    env["PYTHONPATH"] = str(PLUGIN_DIR)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "pytest_run_outcome", "-o", "addopts=",
         "-p", "no:cacheprovider", "-q", "--rootdir", str(tmp_path), str(tmp_path)],
        capture_output=True, text=True, cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not list(tmp_path.glob("*.json"))
