# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pytest configuration for hypergumbo-lang-mainstream tests.

Includes self-healing pytest wrapper repair (ADR-0010).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest


def _find_repo_root() -> Path | None:
    """Find the repo root by looking for .git directory."""
    current = Path(__file__).resolve().parent
    for _ in range(10):  # Limit search depth
        if (current / ".git").exists():
            return current
        if current.parent == current:
            break
        current = current.parent
    return None


def _find_venv_dir(repo_root: Path) -> Path | None:
    """Find the venv directory, checking common names."""
    for candidate in [".venv", "venv", ".env", "env"]:
        venv_path = repo_root / candidate
        if venv_path.is_dir() and (venv_path / "bin" / "activate").exists():
            return venv_path
    return None


def _wrapper_is_valid(venv_dir: Path) -> bool:
    """Check if the pytest wrapper is our smart-test wrapper."""
    wrapper = venv_dir / "bin" / "pytest"
    if not wrapper.exists():
        return False
    try:
        content = wrapper.read_text()
        return "SMART_TEST_ACTIVE" in content
    except Exception:
        return False


def _repair_wrapper(repo_root: Path) -> bool:
    """Repair the pytest wrapper by running install-hooks --repair-shims."""
    install_hooks = repo_root / "scripts" / "install-hooks"
    if not install_hooks.exists():
        return False
    try:
        result = subprocess.run(
            [str(install_hooks), "--repair-shims"],
            capture_output=True,
            timeout=10,
            cwd=str(repo_root),
        )
        return result.returncode == 0
    except Exception:
        return False


@pytest.fixture(scope="session", autouse=True)
def _hg_installed_backends_off_for_shared_setup() -> "Iterator[None]":
    """The fixture below, for what runs before any test's own: a fixture a
    module or a class shares is set up first, and may survey a repository."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "0")
        patch.setenv("HYPERGUMBO_SCIP_PYTHON", "0")
        patch.setenv("HYPERGUMBO_SCIP_GO", "0")
        # A test's small repository is not refused on a machine short of memory
        # (``memory_forecast``).
        patch.setenv("HYPERGUMBO_FORCE_HEAVY", "1")
        patch.setattr("hypergumbo_core.backend_consent._installed", lambda _backend, _root: False)
        yield


@pytest.fixture(autouse=True)
def _hg_installed_backends_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the installed type-checker backends out of this package's tests.

    The tests here are about the tree-sitter analyzers. The scip-typescript
    backend is on by default whenever its binary is installed, so a test
    that surveys a TypeScript or JavaScript fixture would otherwise measure
    the merged map of both arms on a machine that has the binary and the
    syntax arm alone on one (CI) that does not: 21 tests of seven files
    asserted the syntax arm's own resolution and failed with the binary
    present. scip-python is on by default the same way. Both are turned off by
    their environment variables, the documented off-switch; rust-analyzer and
    scip-java, which are asked about, count as not installed.
    """
    monkeypatch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "0")
    monkeypatch.setenv("HYPERGUMBO_SCIP_PYTHON", "0")
    monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "0")
    monkeypatch.setattr("hypergumbo_core.backend_consent._installed", lambda _backend, _root: False)


@pytest.fixture(autouse=True)
def isolate_hypergumbo_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate ``~/.cache/hypergumbo/`` per test to prevent state leakage.

    Mirrors the fixture in hypergumbo-core/tests/conftest.py.  BRANCHES
    tests call ``run_behavior_map(tmp_path, ...)`` which uses the cache;
    without isolation, stale results from prior pytest sessions can
    short-circuit auto-run checks and cause flaky failures under xdist.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "_xdg_cache"))


@pytest.fixture(autouse=True)
def _hg_no_declared_test_inputs_after_test() -> Iterator[None]:
    """Leave no declared test-input directories behind (ADR-0004 point 10).

    ``declared_test_inputs`` holds ONE process-wide declaration that every
    test predicate consults. A test that installs one -- by
    ``install_declaration``, or by a code path that installs and does not
    restore -- would otherwise reclassify files in every later test this
    xdist worker runs, and the failure would surface as a random
    misclassification in an unrelated test.
    ``test_declared_test_inputs_isolation.py`` proves this fixture is needed
    and works.
    """
    yield
    from hypergumbo_core.declared_test_inputs import install_declaration

    install_declaration(None)


def pytest_configure(config):
    """Ensure pytest wrapper is intact; repair and re-exec if needed."""
    if os.environ.get("SMART_TEST_ACTIVE"):
        return

    repo_root = _find_repo_root()
    if repo_root is None:
        return

    venv_dir = _find_venv_dir(repo_root)
    if venv_dir is None:
        return

    if _wrapper_is_valid(venv_dir):
        return

    if _repair_wrapper(repo_root):
        print(
            "\n⚠️  pytest wrapper repaired. Re-running through smart-test...\n",
            file=sys.stderr,
        )
        os.execv(sys.argv[0], sys.argv)  # noqa: S606 - intentional re-exec
    else:
        import warnings
        warnings.warn(
            "pytest wrapper repair failed. Run ./scripts/install-hooks to fix.",
            stacklevel=1,
        )
