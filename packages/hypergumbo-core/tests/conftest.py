# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pytest configuration for hypergumbo-core tests.

Includes self-healing pytest wrapper repair (ADR-0010) and an
autouse fixture that isolates the hypergumbo cache directory per
test to prevent state leakage between pytest sessions.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest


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
    snapshot, so every save/restore round-trips the complete set. Mirrored in
    the repo-root ``conftest.py`` for cross-package runs whose rootdir is the
    repo root rather than this package.
    """
    from hypergumbo_core.analyze.registry import ensure_discovered

    ensure_discovered()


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


@pytest.fixture(autouse=True)
def _hg_environment_restored_after_test() -> Iterator[None]:
    """Hand the next test the environment this one was given.

    ``hypergumbo_core.cli`` writes ``--backend`` into ``os.environ`` (one
    variable per opt-in backend) for the rest of the process, and
    ``monkeypatch.delenv(name, raising=False)`` records nothing to undo for a
    variable that was absent. A test calling ``main`` in-process therefore
    switches a backend on or off for every later test of its xdist worker.

    The repository-root ``conftest.py`` holds the same fixture, and a run of
    this package alone never loads that file: this package's
    ``pyproject.toml`` has a ``[tool.pytest.ini_options]`` table, so pytest
    looks for conftest files no higher than ``packages/hypergumbo-core``. The
    per-package CI job, ``scripts/check-package-coverage`` and the
    each-package-alone step of ``scripts/prepr`` are such runs. In a run from
    the repository root this one takes the root one's place for this
    package's tests (same name, nearer conftest).

    Defined before the fixtures below so that it is set up first and torn
    down last: it takes its copy before ``isolate_hypergumbo_cache`` pins the
    cache variables, and ``monkeypatch`` has undone those by the time it
    compares. ``test_environment_restored_in_a_package_run.py`` proves it is
    needed and works.
    """
    before = dict(os.environ)
    yield
    if os.environ != before:
        os.environ.clear()
        os.environ.update(before)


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
        patch.setattr("hypergumbo_core.backend_consent._installed", lambda _backend, _root: False)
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
    monkeypatch.setattr("hypergumbo_core.backend_consent._installed", lambda _backend, _root: False)


@pytest.fixture(autouse=True)
def isolate_hypergumbo_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate ``~/.cache/hypergumbo/`` per test to prevent state leakage.

    Hypergumbo caches analysis results under
    ``~/.cache/hypergumbo/<fingerprint>/results/<state_hash>/`` keyed
    by the absolute path of the analyzed repo.  pytest rotates only
    the last few ``pytest-<N>`` tmpdirs, so the same ``tmp_path``
    string is recreated across pytest sessions and yields the same
    fingerprint.  Because the cache is never cleaned, a stale results
    file from a previous session can survive into a later one and
    short-circuit auto-run code paths whose tests assert that no
    cache hit occurred.

    Tests that explicitly want the default ``XDG_CACHE_HOME`` (e.g.,
    ``test_xdg_cache_base_default``) can still call
    ``monkeypatch.delenv("XDG_CACHE_HOME", raising=False)`` to undo
    this isolation for the duration of the test.

    ``HF_HOME`` is pinned to the user's real cache so HuggingFace Hub
    doesn't see the per-test ``XDG_CACHE_HOME`` as an empty cache and
    re-download the model weights (``microsoft/unixcoder-base``) into each
    pytest-xdist worker's tmpdir. Without this pin, /tmp tmpfs fills within a single suite run.

    ``HF_HUB_OFFLINE=1`` forces HF Hub to skip every network call —
    including the xet daemon's cache-freshness ping that ignores
    ``local_files_only=True`` and hangs forever on a CLOSE-WAIT'd proxy
    connection. Tests don't need fresh model weights; they need
    reproducibility, which offline-mode delivers cheaply.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "_xdg_cache"))
    # What a survey in a test writes down for other runs stays in the test, and
    # beside its directory: in it, a test that analyses ``tmp_path`` would find
    # the run's own record there as a source file.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path.with_name(tmp_path.name + "_xdg_state")))
    monkeypatch.setenv("HF_HOME", str(Path.home() / ".cache" / "huggingface"))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")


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


@pytest.fixture(autouse=True)
def _hg_no_analysis_root_after_test() -> Iterator[None]:
    """Leave no declared analysis root behind (``tool_path.set_analysis_root``).

    ``cli._main`` declares the repository a command analyses and restores the
    previous value on every exit path; a test that declares one itself and
    fails before restoring would make every later test of its xdist worker
    keep that directory's ``PATH`` entries out of every launch.
    """
    yield
    from hypergumbo_core.tool_path import restore_analysis_root

    restore_analysis_root(None)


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


@pytest.fixture
def record_reads():
    """``record_reads(conn, test_ids, spawns={})``: give each test a read
    record in the index ``conn``, as the recorder plugin's fold would after a
    run in which the test passed, started the programs ``spawns`` names for
    it (``{test_id: ["python"]}``) and read nothing.

    No narrowing drops a test that has no read record, because the record is
    what says whether the test started a child process coverage did not
    measure. A test of narrowing that builds its index from coverage alone
    therefore needs this before anything can be dropped. Ids are relative to
    the repository, as the recorder writes them.
    """
    from hypergumbo_core import prose_only

    def record(conn, test_ids, spawns=None):
        prose_only.ensure_schema(conn)
        for test_id in test_ids:
            test_file = test_id.split("::")[0]
            started = ",".join(f"subprocess.Popen:{program}"
                               for program in (spawns or {}).get(test_id, ()))
            conn.execute(
                "INSERT OR REPLACE INTO read_test (test_id, test_file, opaque, observed) "
                "VALUES (?, ?, ?, 1)", (test_id, test_file, started))
            conn.execute(
                "INSERT OR IGNORE INTO read_expected (test_file, test_id) VALUES (?, ?)",
                (test_file, test_id))
        conn.commit()

    return record


@pytest.fixture(scope="session")
def build_once(tmp_path_factory):
    """``build_once(name, build)``: ``build()``'s JSON result, computed by one
    xdist worker per session and loaded by the rest.

    For a module- or session-scoped fixture whose build is expensive: under
    xdist's ``load`` mode every worker that gets one of the module's tests
    builds it again (WI-nupit). See ``tests/helpers_build_once.py``.
    """
    # BY PATH, NOT BY NAME. The root pyproject puts tests/ on pythonpath, but
    # a run of core tests alone is configured by this package's own pyproject,
    # which does not, and `import helpers_build_once` then fails.
    import importlib.util

    helper_path = Path(__file__).resolve().parents[3] / "tests" / "helpers_build_once.py"
    spec = importlib.util.spec_from_file_location("helpers_build_once", helper_path)
    assert spec and spec.loader, helper_path
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    shared = helper.shared_session_dir(tmp_path_factory.getbasetemp()) / "build-once"

    def _build_once(name: str, build):
        return helper.build_once_in(shared, name, build)

    return _build_once


class GitRepoBuilder:
    """A throwaway git repository with known history, for ``hypergumbo jank`` tests.

    Commit times are set explicitly (``GIT_COMMITTER_DATE``), so period
    tests do not depend on when they run.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.clock = 1_767_225_600  # 2026-01-01T00:00:00Z
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "jank@example.invalid")
        self.git("config", "user.name", "jank")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")

    def git(self, *args: str, time: int | None = None) -> str:
        env = dict(os.environ)
        if time is not None:
            stamp = f"@{time} +0000"
            env.update(GIT_COMMITTER_DATE=stamp, GIT_AUTHOR_DATE=stamp)
        git = shutil.which("git") or "git"
        return subprocess.run(  # nosec B603
            [git, "-C", str(self.root), *args], check=True, capture_output=True,
            text=True, env=env,
        ).stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def write_bytes(self, path: str, data: bytes) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def lines(self, path: str, count: int, tag: str = "x") -> None:
        """Write ``count`` distinct lines to ``path``."""
        self.write(path, "".join(f"{tag}{i}\n" for i in range(count)))

    def move(self, src: str, dst: str) -> None:
        (self.root / dst).parent.mkdir(parents=True, exist_ok=True)
        self.git("mv", src, dst)

    def remove(self, path: str) -> None:
        self.git("rm", "-q", path)

    def commit(self, message: str = "change", *, at: int | None = None) -> str:
        """Commit everything; ``at`` is the commit time (default: one day after the last)."""
        self.clock = at if at is not None else self.clock + 86_400
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, time=self.clock)
        return self.git("rev-parse", "HEAD").strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> GitRepoBuilder:
    """A fresh :class:`GitRepoBuilder` in its own directory."""
    return GitRepoBuilder(tmp_path / "repo")
