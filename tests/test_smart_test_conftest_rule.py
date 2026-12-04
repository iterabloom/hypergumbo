# SPDX-License-Identifier: AGPL-3.0-or-later
"""A conftest change selects every test file the conftest governs, by both names.

pytest collects ``test_*.py`` and ``BRANCHES_test_*.py`` here (``python_files``
in pyproject.toml). The rule's arm for a PACKAGE conftest listed both; its arm
for a ROOT conftest listed ``test_*.py`` alone, so a change to the root
conftest selected none of the ``BRANCHES_test_*.py`` files, which it governs
like every other test.

The root suite (``tests/``) is listed by ``test_*.py`` alone in the rules for
fixtures, documents, playbooks and catalogue data. That is sound while no
``BRANCHES_test_*.py`` file lives there, and the last test here fails on the
commit that adds one.

THE HARNESS is ``test_smart_test_zero_collect``'s: the shipped script in a
throwaway git repository. ``--no-narrow`` keeps coverage narrowing out of the
question: what it does with a conftest change is another matter.
"""

# covers: scripts/smart-test
from __future__ import annotations

from pathlib import Path

import pytest

from test_smart_test_zero_collect import REPO_ROOT, _commit, _fixture_repo, _smart_test

_TEST = "def test_it():\n    assert True\n"
_FILES = {
    "conftest.py": "import pytest\n",
    "tests/test_root.py": _TEST,
    "packages/p/tests/conftest.py": "import pytest\n",
    "packages/p/tests/test_a.py": _TEST,
    "packages/p/tests/BRANCHES_test_b.py": _TEST,
    "packages/q/tests/test_c.py": _TEST,
    "packages/q/tests/BRANCHES_test_d.py": _TEST,
}


def _selected(tmp_path: Path, changed: str) -> set[str]:
    repo = _fixture_repo(tmp_path, _FILES)
    (repo / changed).write_text("import pytest\n\nPROBE = 1\n")
    _commit(repo)
    done = _smart_test(repo, tmp_path, "--manifest", "--no-narrow")
    assert done.returncode == 0, done.stdout + done.stderr
    manifest = (repo / ".ci" / "affected-tests.txt").read_text().splitlines()
    return {line for line in manifest if line and not line.startswith("#")}


def test_a_root_conftest_change_selects_both_names_everywhere(tmp_path) -> None:
    assert _selected(tmp_path, "conftest.py") == {
        "tests/test_root.py",
        "packages/p/tests/test_a.py", "packages/p/tests/BRANCHES_test_b.py",
        "packages/q/tests/test_c.py", "packages/q/tests/BRANCHES_test_d.py",
    }


def test_a_package_conftest_change_selects_both_names_of_its_package(tmp_path) -> None:
    assert _selected(tmp_path, "packages/p/tests/conftest.py") == {
        "packages/p/tests/test_a.py", "packages/p/tests/BRANCHES_test_b.py",
    }


def test_the_root_suite_holds_no_file_its_listings_would_miss() -> None:
    """Four rules list the root suite as ``tests/test_*.py``. A
    ``BRANCHES_test_*.py`` file added under ``tests/`` would be selected by
    none of them: give those listings both names before adding one."""
    assert not sorted(p.name for p in (REPO_ROOT / "tests").glob("BRANCHES_test_*.py"))


@pytest.mark.parametrize("listing", [
    'ls tests/test_*.py tests/BRANCHES_test_*.py',
    'ls packages/*/tests/test_*.py packages/*/tests/BRANCHES_test_*.py',
])
def test_the_root_arm_names_both(listing: str) -> None:
    text = (REPO_ROOT / "scripts" / "smart-test").read_text()
    assert text.count(listing) == 1
