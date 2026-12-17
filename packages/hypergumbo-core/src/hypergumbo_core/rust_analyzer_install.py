# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installer + availability helpers for the ``rust-analyzer`` binary (WI-dotud).

The rust-analyzer backend (WI-duzul) depends on the ``rust-analyzer``
executable being resolvable on the user's ``PATH``. This module mirrors
the ``gitleaks`` / ``embeddings`` installer pattern already in this
package so ``hypergumbo install-rust-analyzer`` slots cleanly next to
``hypergumbo install-gitleaks`` and ``hypergumbo install-embeddings``.

Install strategy
----------------
``rust-analyzer`` is primarily distributed through two channels:

1. **rustup component** — ``rustup component add rust-analyzer`` on a
   developer machine that already has ``rustup`` will install the
   matching rust-analyzer for the user's DEFAULT toolchain and surface it
   via the rustup shim that's already on ``PATH``. This is the upstream-
   blessed path: it picks up a version compatible with the installed
   Rust toolchain automatically and handles updates through the usual
   ``rustup update`` flow.

2. **Static binary download** — GitHub Releases pre-built binaries from
   ``rust-lang/rust-analyzer``. This is the fallback when ``rustup`` is
   not present on ``PATH`` (some CI environments, some containers).

This first cut only implements path 1 because ``rustup`` is ubiquitous
on the kinds of machines that would benefit from the SCIP backend
(development boxes with a full Rust toolchain). Path 2 (GitHub-release
binary download, extraction, XDG cache install, PATH wiring) is tracked
as a follow-up WI if the rustup-only path proves insufficient.

Uninstall is symmetric: when we installed via rustup, we remove via
``rustup component remove rust-analyzer``.

Which toolchain
---------------
rustup acts on the ACTIVE toolchain, and a ``rust-toolchain.toml`` in its
working directory or above names that toolchain. Both launches start in
:func:`~hypergumbo_core.tool_path.neutral_directory` (the filesystem root),
so they act on the user's default toolchain whatever directory the command
is typed in. That is the only toolchain hypergumbo uses: the availability
probe asks from the root, and the index run starts ``rust-analyzer scip`` in
a scratch directory, not the workspace (``hypergumbo_lang_rust_analyzer.invoke``),
so the rustup proxy answers for the default toolchain in both. A component
added to a repository's pinned toolchain could serve neither. Components installed outside
this module (e.g. a system package or a hand-copied binary) are left
alone — we never clobber user-managed installs.

Availability check
------------------
Two probes, both needed for the SCIP backend to activate:
:func:`is_rust_analyzer_available` checks that the ``rust-analyzer`` binary on
PATH, outside the analysed repository, answers ``--version`` from a scratch
directory (:mod:`hypergumbo_core.tool_probe`), and :func:`is_rust_analyzer_integration_installed`
checks that the ``hypergumbo-lang-rust-analyzer`` Python package is importable
(WI-jinoh). ``--backend rust-analyzer`` exits at parse time unless both pass;
``install-rust-analyzer --check`` prints each, and the ``add-extras --check``
row requires both. The binary probe alone is what the backend's own gate
(``hypergumbo_lang_rust_analyzer.gate``), backend selection and the
partial-install warnings call.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess  # nosec B404 — required for rustup invocations
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional

from .tool_path import Which, neutral_directory
from .tool_probe import unavailable_reason


def finds_a_cargo_project(repo_root: Path) -> bool:
    """Whether ``rust-analyzer scip <repo_root>`` has a Cargo project to index there.

    It looks for a ``Cargo.toml`` in the directory it is given and in that
    directory's own subdirectories, and no deeper. Read off rust-analyzer 1.94.0
    by a build script that leaves a mark: at those two depths it ran; two and
    four levels down rust-analyzer stopped with "no project" and it did not. A
    repository whose only Rust lies deeper (a test fixture, say) is one the
    backend neither runs nor helps, so nobody is asked about it. (It also looks
    upward; a directory inside a crate is not asked about and not indexed.)
    """
    return (repo_root / "Cargo.toml").is_file() or any(repo_root.glob("*/Cargo.toml"))


def is_rust_analyzer_integration_installed() -> bool:
    """Return True iff the ``hypergumbo-lang-rust-analyzer`` Python wrapper imports.

    Distinct from :func:`is_rust_analyzer_available`, which only checks the
    rustup-installed binary on ``PATH``. The SCIP backend needs both —
    the binary to invoke and the Python integration package to drive it.

    BUG-06 (WI-jinoh): the published v4.1.0 ``hypergumbo`` distribution
    has the binary installer but does not ship the integration package
    in ``Requires-Dist``, so ``--backend rust-analyzer`` silently
    no-ops. Callers gate on this helper to surface the structural
    absence at CLI parse time rather than letting the user think they
    engaged the SCIP backend when they didn't.

    Uses :func:`importlib.util.find_spec` rather than a real ``import``
    so the check is side-effect-free even when the package is present —
    we don't want to load the integration's import-time module-level
    code as a side effect of every CLI invocation that happens to pass
    ``--backend``.
    """
    return importlib.util.find_spec("hypergumbo_lang_rust_analyzer") is not None


def is_rust_analyzer_available(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> bool:
    """Return True when the ``rust-analyzer`` binary is functional.

    The binary must resolve outside ``repo_root`` and answer ``--version``
    (5 s, exit 0), asked from the filesystem root: the shared probe in
    :mod:`hypergumbo_core.tool_probe`, which says why it never runs from the
    analysed repository (the rustup proxy reads that directory's
    ``rust-toolchain.toml``, whose ``path`` can name a program of the
    repository: the filed repro ran one on every ``survey``).

    The ``--version`` round-trip, not ``which`` alone, catches the
    rustup-proxy-without-component case: ``~/.cargo/bin/rust-analyzer``
    exists for every rustup install, and errors (``Unknown binary
    'rust-analyzer' in official toolchain``) until the component is added.
    From the root the proxy answers for the user's DEFAULT
    toolchain, so a repository that pins a toolchain with rust-analyzer
    installed only there probes as unavailable.

    ``which`` (``shutil.which``'s shape, asked with ``path=``) and ``runner``
    are injectable so tests can exercise every branch without shelling out.
    """
    return unavailable_reason(
        "rust-analyzer", timeout=5.0, repo_root=repo_root, environ=environ,
        which=which, runner=runner,
    ) is None


def install_rust_analyzer(
    *,
    quiet: bool = False,
    which: Optional[Callable[[str], Optional[str]]] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> bool:
    """Install ``rust-analyzer`` into the default toolchain via rustup.

    Returns success. rustup starts in the filesystem root, so a toolchain
    file of the directory the command was typed in is not read (see the
    module docstring, "Which toolchain").

    When ``rustup`` is not on ``PATH`` the function prints the copy-paste
    steps from :mod:`install_steps` and returns False — explicitly
    not attempting the static-binary-download fallback in this first
    cut (see module docstring).

    ``which`` and ``runner`` are injectable to make the function
    testable without a real ``rustup`` invocation.
    """
    resolve = which if which is not None else shutil.which
    run = runner if runner is not None else subprocess.run

    rustup = resolve("rustup")
    if rustup is None:
        from .install_steps import rust_analyzer_install_steps

        print(
            f"Error: rustup is not on PATH.\n\n{rust_analyzer_install_steps(which=resolve)}",
            file=sys.stderr,
        )
        return False

    if not quiet:
        print("Installing rust-analyzer via rustup...")

    try:
        completed = run(  # nosec B603
            [rustup, "component", "add", "rust-analyzer"],
            capture_output=True,
            timeout=300.0,
            cwd=neutral_directory(),
        )
    except subprocess.TimeoutExpired:
        print(
            "Error: rustup component add rust-analyzer timed out.",
            file=sys.stderr,
        )
        return False
    except OSError as exc:
        print(f"Error invoking rustup: {exc}", file=sys.stderr)
        return False

    if completed.returncode != 0:
        stderr = completed.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        print(
            f"Error: rustup component add rust-analyzer exited "
            f"{completed.returncode}. {stderr.strip()}",
            file=sys.stderr,
        )
        return False

    if not quiet:
        print("  Done!")
    return True


def uninstall_rust_analyzer(
    *,
    quiet: bool = False,
    which: Optional[Callable[[str], Optional[str]]] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> bool:
    """Remove ``rust-analyzer`` from the default toolchain via rustup.

    Returns success. rustup starts in the filesystem root, as for the
    install.

    Non-rustup installs (system package manager, hand-copied binary)
    are left alone — uninstall is a no-op success in that branch so the
    CLI surface can be idempotent without clobbering user-managed
    binaries.
    """
    resolve = which if which is not None else shutil.which
    run = runner if runner is not None else subprocess.run

    rustup = resolve("rustup")
    if rustup is None:
        if not quiet:
            print(
                "rustup not on PATH; nothing to uninstall via "
                "hypergumbo. If rust-analyzer was installed outside "
                "rustup, remove it manually.",
            )
        return True

    if not quiet:
        print("Removing rust-analyzer via rustup...")

    try:
        completed = run(  # nosec B603
            [rustup, "component", "remove", "rust-analyzer"],
            capture_output=True,
            timeout=120.0,
            cwd=neutral_directory(),
        )
    except subprocess.TimeoutExpired:
        print(
            "Error: rustup component remove rust-analyzer timed out.",
            file=sys.stderr,
        )
        return False
    except OSError as exc:
        print(f"Error invoking rustup: {exc}", file=sys.stderr)
        return False

    if completed.returncode != 0:
        stderr = completed.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        print(
            f"Error: rustup component remove rust-analyzer exited "
            f"{completed.returncode}. {stderr.strip()}",
            file=sys.stderr,
        )
        return False

    if not quiet:
        print("  Done!")
    return True
