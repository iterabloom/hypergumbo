# SPDX-License-Identifier: AGPL-3.0-or-later
"""smart-test answers a request for help itself.

HELP. ``--help`` and ``-h`` print smart-test's own switches and exit 0 before
the script does anything else: no lock, no stopped graph rebuild, no
selection, no file written. Without that case the argument loop hands every
``-*`` it does not name to pytest, so a request for help started a run's
selection and ended with pytest's usage text in the log. ``--pytest-help``
prints pytest's own. The help text is the ``Usage:`` block of the script's
header, so there is one list, and a test holds every switch the argument loop
names to appear in it.

THE HARNESS is ``test_smart_test_zero_collect``'s: the shipped script copied
into a throwaway git repository, run for real.
"""

# covers: scripts/smart-test
from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_smart_test_zero_collect import SMART_TEST, _fixture_repo, _smart_test

_TEXT = SMART_TEST.read_text()

QUICK = "def test_quick():\n    assert True\n"


def _repo(tmp_path: Path) -> Path:
    return _fixture_repo(tmp_path, {"tests/test_quick.py": QUICK})


# --------------------------------------------------------------------------
# Help.

def _named_switches() -> set[str]:
    """Every switch the argument loop names in an arm of its own."""
    loop = _TEXT[_TEXT.index('for arg in "$@"; do\n    if [[ "$EXPECT_OPTION_VALUE"'):]
    loop = loop[:loop.index("\ndone\n")]
    return set(re.findall(r"^\s+(--[a-z][a-z-]*)\) ", loop, re.MULTILINE))


@pytest.mark.parametrize("spelling", ["--help", "-h"])
def test_help_prints_the_switches_and_starts_nothing(tmp_path, spelling: str) -> None:
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, spelling)
    assert done.returncode == 0, done.stderr
    assert "Usage:" in done.stdout and "--no-pass-cache" in done.stdout
    assert not (repo / ".ci").exists(), "the lock, a manifest or a log was written"
    assert not (tmp_path / "home" / "hg-calls.log").exists(), "a selection started"
    assert "Running" not in done.stdout + done.stderr
    assert "graph rebuild" not in done.stderr


def test_help_names_every_switch_of_the_argument_loop(tmp_path) -> None:
    named = _named_switches()
    assert {"--full", "--manifest", "--fresh-graph", "--no-prose-rule"} <= named, (
        "the loop was not read")
    shown = _smart_test(_repo(tmp_path), tmp_path, "--help").stdout
    missing = sorted(s for s in named | {"--help", "--pytest-help"}
                     if not re.search(rf"(?<![a-z-]){re.escape(s)}(?![a-z-])", shown))
    assert not missing, f"switches the help text leaves out: {missing}"
    assert not [line for line in shown.splitlines() if line.startswith("#")], (
        "the comment marks are not part of the text")


def test_a_help_request_after_the_double_dash_is_not_one(tmp_path) -> None:
    """After ``--`` every argument is a test target, ``--help`` too."""
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, "tests/test_quick.py", "--", "--help")
    assert "Usage:\n" not in done.stdout
    assert (repo / ".ci").exists(), "a run started, as asked"


def test_pytest_help_prints_pytests_own_and_starts_nothing(tmp_path) -> None:
    repo = _repo(tmp_path)
    done = _smart_test(repo, tmp_path, "--pytest-help")
    assert done.returncode == 0, done.stderr
    assert "usage: pytest" in done.stdout or "positional arguments" in done.stdout
    assert "--junit-xml" in done.stdout
    assert not (repo / ".ci").exists()
