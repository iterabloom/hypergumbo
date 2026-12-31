# SPDX-License-Identifier: AGPL-3.0-or-later
"""A test the cron's agent-infra step skips must still run somewhere.

``test-agent-infra`` runs the top-level ``tests/`` with NO hypergumbo package
installed, on purpose: that is how it caught tests importing hypergumbo_core
off a ``sys.path`` entry a sibling test leaked (INV-vazuh, in the step's own
comment). A top-level test whose subject needs the installed packages
(``tests/test_score_readability.py`` loads a script that imports tree_sitter
and hypergumbo_core) cannot pass there, and installing the packages into the
step would retire the premise. So such a test is ``--ignore``d there and run
by ``test-all-packages``, which installs everything.

The guard: every ``--ignore`` on the agent-infra pytest names a file that
``test-all-packages`` runs. An ignore without the matching run would drop the
test from the cron silently.

The other direction is guarded too. A top-level test that imports a hypergumbo
package other than ``hypergumbo_core`` cannot be collected in that step: core's
source is put on the path by name (``tests/helpers_package_src.py``), and
nothing else is there. Pull-request runs install every package, so such a test
is green until the scheduled run, where the whole step goes red on one
collection error. So every ``tests/test_*.py`` whose import statements name
another hypergumbo package must be on the ignore list. What this reads is the
import statements of the test module itself: a package reached through
``importlib.import_module``, a helper module or a script the test loads is not
seen.
"""

# covers: .woodpecker/full-suite.yml
from __future__ import annotations

import ast
import re
from pathlib import Path

# A HARD import: importorskip could only make this guard skip silently.
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
FULL_SUITE = REPO_ROOT / ".woodpecker" / "full-suite.yml"


def _commands(step_name: str) -> str:
    steps = yaml.safe_load(FULL_SUITE.read_text())["steps"]
    step = next(s for s in steps if s["name"] == step_name)
    return "\n".join(step["commands"])


#: The one hypergumbo package a top-level test can import where none is installed.
REACHABLE_UNINSTALLED = frozenset({"hypergumbo_core"})


def _packages_imported(source: str) -> set[str]:
    """The hypergumbo packages a module's import statements name, at any depth."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return {name for name in found if name == "hypergumbo" or name.startswith("hypergumbo_")}


def _needing_an_install(tests_dir: Path) -> dict[str, list[str]]:
    """``{tests/test_x.py: [packages]}`` for each test module that imports a
    hypergumbo package the agent-infra step cannot reach."""
    needing: dict[str, list[str]] = {}
    for path in sorted(tests_dir.glob("test_*.py")):
        beyond = _packages_imported(path.read_text()) - REACHABLE_UNINSTALLED
        if beyond:
            needing[f"tests/{path.name}"] = sorted(beyond)
    return needing


def _ignored() -> list[str]:
    return re.findall(r"--ignore=(\S+)", _commands("test-agent-infra"))


def test_the_readability_test_is_ignored_where_nothing_is_installed() -> None:
    assert "tests/test_score_readability.py" in _ignored()


def test_the_smart_test_bed_is_ignored_where_nothing_is_installed() -> None:
    assert "tests/test_smart_test_bed.py" in _ignored()


def test_the_go_import_versioning_measure_is_ignored_where_nothing_is_installed() -> None:
    """Its subject imports hypergumbo_lang_mainstream, which the step lacks."""
    assert "tests/test_measure_go_import_versioning.py" in _ignored()


def test_the_real_measure_arms_survey_is_ignored_where_nothing_is_installed() -> None:
    """It runs ``python -m hypergumbo_core survey`` through scripts/measure-arms."""
    assert "tests/test_measure_arms_survey.py" in _ignored()


def test_the_tracker_s_sync_through_the_gate_is_ignored_where_nothing_is_installed() -> None:
    """It imports ``hypergumbo_tracker``. Left in, the whole step goes red on one
    collection error, in the scheduled run and nowhere else."""
    assert "tests/test_tracker_sync_through_gate.py" in _ignored()


def test_every_ignored_test_runs_where_the_packages_are_installed() -> None:
    packages = _commands("test-all-packages")
    assert "pip install -e packages/hypergumbo-core" in packages
    runs = re.findall(r"^\s*pytest\b.*$", packages, re.MULTILINE)
    for path in _ignored():
        assert (REPO_ROOT / path).is_file(), f"--ignore names a missing file: {path}"
        assert any(path in line for line in runs), f"{path} is ignored by test-agent-infra and run nowhere"


def test_an_import_of_a_package_the_step_lacks_is_seen_at_any_depth(tmp_path: Path) -> None:
    (tmp_path / "test_top.py").write_text("from hypergumbo_tracker import sync\n")
    (tmp_path / "test_inside.py").write_text(
        "def test_it():\n    import hypergumbo_lang_mainstream.go as go\n")
    (tmp_path / "test_core_only.py").write_text(
        "import json\nfrom hypergumbo_core.ir import Edge\nfrom . import hypergumbo_tracker\n")
    (tmp_path / "helpers_not_a_test.py").write_text("import hypergumbo_tracker\n")
    (tmp_path / "test_named_alike.py").write_text("import hypergumbolike\n")
    assert _needing_an_install(tmp_path) == {
        "tests/test_inside.py": ["hypergumbo_lang_mainstream"],
        "tests/test_top.py": ["hypergumbo_tracker"],
    }


def test_every_test_that_imports_a_package_the_step_lacks_is_ignored_there() -> None:
    """Without the ignore the scheduled run goes red on a collection error, and no
    pull-request run shows it: those install every package."""
    ignored = set(_ignored())
    unguarded = {path: packages for path, packages
                 in _needing_an_install(REPO_ROOT / "tests").items() if path not in ignored}
    assert not unguarded, (
        "these top-level tests import a package test-agent-infra does not have; add each "
        f"to its --ignore list and to test-all-packages' run: {unguarded}")
    assert "tests/test_measure_go_import_versioning.py" in _needing_an_install(REPO_ROOT / "tests")
