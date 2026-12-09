# SPDX-License-Identifier: AGPL-3.0-or-later
"""No two test directories hold a Python module of the same basename.

The test directories (``tests/`` and every ``packages/*/tests/``) are not
packages, so pytest imports each module in them under its bare basename
(``rootdir``-relative import mode ``prepend``). Two modules named
``test_x.py`` -- or two helpers both named ``_helpers.py`` -- in two
directories collide when one run collects both, as ``smart-test --full``
and the cron's whole-suite run do: the second is an "import file mismatch"
or, worse, imports the first one's helper. A run of one package at a time
never sees it.

Fixture trees (a directory named ``fixtures`` or ``fixture``) hold source
for the analyzers to read, not modules pytest imports, and are left out;
so are ``__init__.py`` and ``conftest.py``, which pytest handles per
directory.
"""
# covers: tests/*.py, packages/*/tests/*.py
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKIPPED_DIRS = {"fixtures", "fixture", "__pycache__"}
SKIPPED_NAMES = {"__init__.py", "conftest.py"}


def _test_roots() -> list[Path]:
    return [REPO_ROOT / "tests", *sorted((REPO_ROOT / "packages").glob("*/tests"))]


def _modules(root: Path) -> list[Path]:
    found = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if SKIPPED_DIRS.intersection(rel.parts[:-1]) or path.name in SKIPPED_NAMES:
            continue
        found.append(path)
    return found


def shared_basenames(roots: list[Path], base: Path = REPO_ROOT) -> dict[str, list[str]]:
    by_name: dict[str, list[str]] = defaultdict(list)
    for root in roots:
        for path in _modules(root):
            by_name[path.name].append(str(path.relative_to(base)))
    return {name: paths for name, paths in by_name.items() if len(paths) > 1}


def test_no_two_test_modules_share_a_basename() -> None:
    roots = _test_roots()
    assert len(roots) >= 8, roots  # tests/ and the seven packages' tests/: reach first
    clashes = shared_basenames(roots)
    assert not clashes, "\n".join(f"{name}: {', '.join(paths)}"
                                  for name, paths in sorted(clashes.items()))


def test_a_clash_is_found(tmp_path: Path) -> None:
    """The positive control: a clash planted in two scratch directories is
    reported, and the same name inside a fixtures tree is not."""
    a, b = tmp_path / "tests", tmp_path / "packages" / "p" / "tests"
    for d in (a, b, a / "fixtures" / "x"):
        d.mkdir(parents=True)
    (a / "test_same.py").write_text("")
    (b / "test_same.py").write_text("")
    (a / "fixtures" / "x" / "test_other.py").write_text("")
    (b / "test_other.py").write_text("")
    assert shared_basenames([a, b], tmp_path) == {
        "test_same.py": ["tests/test_same.py", "packages/p/tests/test_same.py"]}
