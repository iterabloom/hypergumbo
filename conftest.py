# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pytest configuration for hypergumbo (repo root).

Includes self-healing pytest wrapper repair (ADR-0010).

When pytest is invoked, this conftest.py checks if the .venv/bin/pytest
wrapper is intact. If pip has overwritten it with the standard entry point,
this module repairs it and re-execs through the fixed wrapper, ensuring
smart-test is always used for test selection.

Note: Each package (hypergumbo-core, hypergumbo-lang-*, etc.) has its own
conftest.py with the same self-healing logic. This ensures repair works
regardless of which directory pytest is run from.

Escape hatches:
    python -m pytest ...              # Bypass wrapper completely
    SMART_TEST_ACTIVE=1 pytest ...    # Skip smart-test logic
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest

# Repo root is the directory containing this file
_REPO_ROOT = Path(__file__).resolve().parent


def _hg_tests_are_not_told_about_the_network() -> None:
    """Whether the run was told it has no network is not the tests' to inherit.

    ``HG_CI_NETWORK=none`` is how a pipeline step is told, and the scripts act on
    it: ``git_net`` does not start git, ``scheduled-gate`` does not fetch. The step
    that runs the tests is told too, so a test that runs such a script would run
    it as "told no network" even against a remote on disk or a stand-in, and pass
    or fail by where it was run. A test about the setting sets it for itself.

    Removed here, when this file is imported: that is before anything is
    collected, in the process that starts the run and in every xdist worker. A
    fixture would be too late for a test module that reads the environment as it
    is imported. ``tests/test_ambient_network_setting.py`` proves it is needed
    and works.
    """
    os.environ.pop("HG_CI_NETWORK", None)


_hg_tests_are_not_told_about_the_network()


@pytest.fixture(scope="session", autouse=True)
def _hg_discover_analyzers_before_any_test() -> None:
    """Populate the analyzer registry once per (xdist worker) session, before
    any test can snapshot an incomplete copy of it.

    Root cause (INV-tajik): ``analyze.registry._ANALYZER_REGISTRY`` is filled by
    import-time ``@register_analyzer`` decorators, which do NOT re-fire on
    cached re-imports. So once ``clear_registry()`` runs, a decorator-registered
    analyzer is recoverable only from a saved snapshot — ``ensure_discovered()``
    cannot repopulate it (the modules are already in ``sys.modules``). Tests
    that clear+save+restore the registry (``test_analyzer_registry``,
    ``test_orchestrator_fail_open``) capture an INCOMPLETE (sometimes empty)
    snapshot when full discovery has not run yet, and restore that incomplete
    state; a later consumer's ``ensure_discovered()`` then no-ops on the stale
    ``_discovered`` flag, so ``test_emission_parity_matrix``'s
    ``run_analyzer('python'/'go')`` raises ``KeyError: ... none registered``
    under some pytest-xdist orderings.

    Forcing full discovery here — as a session-scoped autouse fixture, which
    instantiates before any function-scoped clearing fixture on the first
    test — guarantees the registry is fully populated before the first
    snapshot, so every save/restore round-trips the complete set.
    """
    try:
        from hypergumbo_core.analyze.registry import ensure_discovered
    except Exception:  # pragma: no cover - hypergumbo_core is always importable here
        return
    ensure_discovered()


@pytest.fixture(scope="session", autouse=True)
def _hg_git_stays_off_the_network() -> Iterator[None]:
    """No ``git`` a test starts reaches the network: local paths only.

    Many tests run a script in a throwaway repository whose ``origin`` is a real
    URL, because the script reads the URL. Each ``git fetch origin`` such a script
    makes is then a connection to the real host. With the network up it is refused
    in a fraction of a second and nothing shows; with the network cut and packets
    dropped it waits for minutes, so a test with a time limit fails and one without
    passes late. A pipeline run with no network showed both.

    ``GIT_ALLOW_PROTOCOL=file`` makes git refuse every transport but a path on disk,
    at once, in every subprocess that inherits this environment. A script sees the
    failure it saw before: the fetch did not work. A test that means to use the
    network through git sets the variable itself.
    ``tests/test_git_stays_off_the_network.py`` proves it is needed and works.
    """
    before = os.environ.get("GIT_ALLOW_PROTOCOL")
    os.environ["GIT_ALLOW_PROTOCOL"] = "file"
    yield
    if before is None:
        os.environ.pop("GIT_ALLOW_PROTOCOL", None)
    else:
        os.environ["GIT_ALLOW_PROTOCOL"] = before


@pytest.fixture(autouse=True)
def _hg_environment_restored_after_test() -> Iterator[None]:
    """Hand the next test the environment this one was given (WI-holuj).

    ``hypergumbo_core.cli`` writes ``--backend`` into ``os.environ``
    (``HYPERGUMBO_RUST_ANALYZER`` / ``HYPERGUMBO_SCIP_PYTHON``) for the rest
    of the process, and ``monkeypatch.delenv(name, raising=False)`` records
    nothing to undo for a variable that was absent. A test calling ``main``
    in-process therefore switched a backend on or off for every later test of
    its xdist worker, and 21 tests of three files failed whenever the
    scip-python opt-in reached them, depending on how xdist spread the tests.
    Function-scoped and autouse: it takes its copy after every wider-scoped
    fixture has set up, so a module or session fixture's variables are kept;
    ``tests/test_environment_restored_after_each_test.py`` proves it is
    needed and works.
    """
    before = dict(os.environ)
    yield
    if os.environ != before:
        os.environ.clear()
        os.environ.update(before)


def _count_no_backend_as_installed(patch: pytest.MonkeyPatch) -> None:
    """Keep a Rust or Java fixture from stopping a command to ask (``backend_consent``).

    Two CI steps run ``tests/`` with no hypergumbo package installed. There is
    nothing to patch there, and this must not be what fails.
    """
    try:
        from hypergumbo_core import backend_consent
    except ImportError:
        return
    patch.setattr(backend_consent, "_installed", lambda _backend, _root: False)


@pytest.fixture(scope="session", autouse=True)
def _hg_installed_backends_off_for_shared_setup() -> "Iterator[None]":
    """The fixture below, for what runs before any test's own: a fixture a
    module or a class shares is set up first, and may survey a repository."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "0")
        patch.setenv("HYPERGUMBO_SCIP_PYTHON", "0")
        patch.setenv("HYPERGUMBO_SCIP_GO", "0")
        # A test's small repository is not refused on a machine short of memory
        # (``memory_forecast``); a test about the refusal removes this itself.
        patch.setenv("HYPERGUMBO_FORCE_HEAVY", "1")
        _count_no_backend_as_installed(patch)
        yield


@pytest.fixture(autouse=True)
def _hg_installed_backends_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep installed backends out of every test that does not ask for one.

    scip-python, scip-typescript and scip-go are on by default whenever their binary is
    installed, so a test that surveys a Python, TypeScript or Go fixture would measure the merged
    map of both arms on a machine that has the binary and the syntax arm
    alone on one (CI) that does not: whether it passed would depend on what
    is installed where it ran. Turned off here by their environment variables,
    the documented off-switch. rust-analyzer and scip-java are asked about
    instead, and a test has no terminal, so a Rust fixture would stop the
    command wherever rust-analyzer is installed: here neither counts as
    installed when the question is considered. A test about the backend sets the
    variable itself (``monkeypatch.setenv(..., "1")``, or ``delenv`` to
    test the default) or injects its gate; the recorded indexes stand in for
    the binary. Set up after ``_hg_environment_restored_after_test`` (defined
    above it), so that fixture's copy is taken before this one writes, and
    ``monkeypatch`` has undone the write when it compares.
    """
    monkeypatch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "0")
    monkeypatch.setenv("HYPERGUMBO_SCIP_PYTHON", "0")
    monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "0")
    _count_no_backend_as_installed(monkeypatch)


def _find_venv_dir() -> Path | None:
    """Find the venv directory, checking common names."""
    for candidate in [".venv", "venv", ".env", "env"]:
        venv_path = _REPO_ROOT / candidate
        if venv_path.is_dir() and (venv_path / "bin" / "activate").exists():
            return venv_path
    return None


def _wrapper_is_valid(venv_dir: Path) -> bool:
    """Check if the pytest wrapper is our smart-test wrapper, not pip's entry point.

    We check for the SMART_TEST_ACTIVE marker which is unique to our wrapper.
    pip's entry point contains 'from pytest import console_main' instead.
    """
    wrapper = venv_dir / "bin" / "pytest"
    if not wrapper.exists():
        return False

    try:
        content = wrapper.read_text()
        # Our wrapper contains this env var check; pip's entry point doesn't
        return "SMART_TEST_ACTIVE" in content
    except Exception:
        return False


def _repair_wrapper() -> bool:
    """Repair the pytest wrapper by running install-hooks --repair-shims."""
    install_hooks = _REPO_ROOT / "scripts" / "install-hooks"

    if not install_hooks.exists():
        return False

    try:
        result = subprocess.run(  # noqa: S603 - trusted internal script
            [str(install_hooks), "--repair-shims"],
            capture_output=True,
            timeout=10,
            cwd=str(_REPO_ROOT),
        )
        return result.returncode == 0
    except Exception:
        return False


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
    try:
        from hypergumbo_core.declared_test_inputs import install_declaration
    except ImportError:  # pragma: no cover - a tree run without hypergumbo_core (the tracker's)
        return
    install_declaration(None)


def pytest_configure(config):
    """Ensure pytest wrapper is intact; repair and re-exec if needed.

    This hook runs early in pytest startup. If we detect the wrapper has been
    overwritten (e.g., by pip install pytest), we repair it and re-exec so
    the test run goes through smart-test.
    """
    # Skip if we're already running through smart-test
    if os.environ.get("SMART_TEST_ACTIVE"):
        return

    # Find the venv
    venv_dir = _find_venv_dir()
    if venv_dir is None:
        return  # No venv, nothing to repair

    # Check if wrapper is valid
    if _wrapper_is_valid(venv_dir):
        return  # Wrapper is intact

    # Wrapper is broken (probably pip overwrote it), try to repair
    if _repair_wrapper():
        print(
            "\n⚠️  pytest wrapper repaired. Re-running through smart-test...\n",
            file=sys.stderr,
        )
        # Re-exec through the now-fixed wrapper
        # This will go through smart-test for proper test selection
        os.execv(sys.argv[0], sys.argv)  # noqa: S606 - intentional re-exec
    else:
        # Repair failed, warn but continue with real pytest
        import warnings

        warnings.warn(
            "pytest wrapper repair failed. Run ./scripts/install-hooks to fix.",
            stacklevel=1,
        )
