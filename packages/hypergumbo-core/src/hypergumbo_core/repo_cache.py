# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a repository's cached results live.

``$XDG_CACHE_HOME/hypergumbo/<fingerprint>/results/<state>/<analyzer>/`` holds
the survey of one state of one repository, made by one version of hypergumbo.
Each part of the path answers one question, so that an answer is never served
to a run it does not fit:

* **which repository** (``_get_repo_fingerprint``): its origin URL and first
  commit, so that two checkouts share an entry, or its path outside git;
* **which state, analysed how** (``_get_repo_state_hash`` and the suffixes
  ``_get_results_cache_dir`` adds): the content of the files, then every setting
  that changes the result and is not in the files;
* **which analyzer** (``analyzer_identity``): the code that made it.

``_get_results_cache_dir`` states each suffix and why it is there. The writes go
through the ``cache`` safety zone, and git is started through
``repo_inspect_git``, so that the repository's own configuration starts nothing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

from .safety_zones import cache_mkdir, repo_inspect_git


def _run_git_command(
    args: list[str], cwd: Path, timeout: int = 5
) -> tuple[int, str, str]:
    """Run a git command and return (returncode, stdout, stderr).

    Args:
        args: Git command arguments (without 'git' prefix).
        cwd: Working directory for the command.
        timeout: Timeout in seconds.

    Returns:
        Tuple of (return_code, stdout, stderr).
    """
    try:
        # repo_inspection safety zone (WI-fasuv): the wrapper resolves git and
        # starts it so the repository's own config can start nothing.
        result = repo_inspect_git(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.returncode, result.stdout, result.stderr
    except Exception:  # pragma: no cover
        return 1, "", ""


def _get_repo_fingerprint(repo_root: Path) -> str:
    """Generate a stable fingerprint for a repository.

    For git repositories, uses the remote origin URL and first commit SHA to create
    a stable identifier that doesn't change when files are modified. This allows
    the cache to be shared across checkouts of the same repo.

    For non-git directories, falls back to hashing the absolute path.

    Args:
        repo_root: Repository root path.

    Returns:
        A 16-character hex fingerprint string.
    """
    import hashlib

    # Check if this is a git repo
    git_dir = repo_root / ".git"
    if git_dir.exists():
        fingerprint_parts = []

        # Get remote origin URL (stable across clones)
        returncode, stdout, _ = _run_git_command(
            ["config", "--get", "remote.origin.url"], cwd=repo_root
        )
        if returncode == 0 and stdout.strip():
            fingerprint_parts.append(stdout.strip())

        # Get first commit SHA (stable identifier for the repo)
        returncode, stdout, _ = _run_git_command(
            ["rev-list", "--max-parents=0", "HEAD"], cwd=repo_root
        )
        if returncode == 0 and stdout.strip():
            # Use first commit if multiple roots
            first_commit = stdout.strip().split("\n")[0]
            fingerprint_parts.append(first_commit)

        if fingerprint_parts:
            combined = ":".join(fingerprint_parts)
            return hashlib.sha256(combined.encode()).hexdigest()[:16]

    # Fallback: hash the absolute path
    abs_path = str(repo_root.resolve())
    return hashlib.sha256(abs_path.encode()).hexdigest()[:16]


def _get_repo_state_hash(repo_root: Path) -> str:
    """Generate a 16-char hash of the current repo state.

    Returns the first 16 hex chars of the spec-defined repo_fingerprint
    (``repo_fingerprint.compute_repo_fingerprint``). The truncated form
    keeps cache-dir names short while inheriting the spec algorithm's
    content-hash semantics — content change → hash change, mtime-only
    change → hash stable.

    Content hashing is what keeps the key stable across mtime-only churn
    such as tracker ``.ops`` files being touched between unrelated
    analysis runs (INV-magul; see INV-tofur and ``repo_fingerprint`` in
    ``docs/hypergumbo-spec.md``).
    """
    from .repo_fingerprint import compute_repo_fingerprint
    return compute_repo_fingerprint(repo_root)[:16]


def _get_xdg_cache_base() -> Path:
    """Get the XDG cache base directory for hypergumbo.

    Returns ~/.cache/hypergumbo/ following XDG Base Directory Specification.
    Uses XDG_CACHE_HOME if set, otherwise defaults to ~/.cache.

    Returns:
        Path to the hypergumbo cache base directory.
    """
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        base = Path(xdg_cache)
    else:
        base = Path.home() / ".cache"

    return base / "hypergumbo"


def _get_results_cache_dir(
    repo_root: Path, *, extra_excludes: "Sequence[str] | None" = None, create: bool = True,
) -> Path:
    """Get or create the results cache directory for current repo state.

    ``create=False`` only names the directory: a command that LOOKS for a
    survey must not leave an empty entry behind when it finds none. Such a
    folder was newer than the entry a later survey wrote into, and the cache's
    housekeeping then took the survey for the stale one (WI-dojot).

    Cache structure (WI-panih):
        ~/.cache/hypergumbo/<fingerprint>/results/<state_hash>[-<backends>]/<analyzer_identity>/

    The third segment is the repo state hash, suffixed with the RESOLVED
    backend set when it is non-empty, names joined by ``+``
    (``-scip_python+scip_typescript``), because which backends were ENABLED
    is run configuration the analyzer identity (code identity) cannot see:
    without the suffix a tree-sitter-only run and a two-arm run of one tree
    would share a dir and return each other's artifact (WI-givib). The suffix
    names only backends that will actually run (on by their chain or by
    default, AND binary installed — ``backend_selection.resolved_backend_set``),
    so a run with none keeps the plain key, and a read command finds such an
    artifact only under the same resolved set (defaults, the environment,
    config or a trust grant, not a one-off flag).
    The same segment is suffixed ``-deps-all`` / ``-deps-<hash>`` when
    installed dependency source is traced (``--trace-deps`` or the
    ``trace_deps`` config key; ``discovery.resolve_trace_deps``), so a traced
    and an untraced survey of one tree never share an entry. It is then
    suffixed ``-cat-<hash>`` with a digest of the user catalogue channels the
    analysis reads (the registry's analysis-stage families: ``frameworks.d``,
    ``dataflow_patterns.d``, ``library_signatures.d`` —
    ``catalogue_home.analysis_channel_token``) and ``-cfg-<hash>`` with a
    digest of ``config.toml`` and ``.hypergumbo.toml``
    (``user_config.config_cache_token``). Neither is repository source the
    state hash sees, and without them a cached survey would keep answering
    after a channel file was added, edited or broken — the broken file never
    read, so never reported. Each suffix is absent when its files are, so a
    user with no channel files and no config keeps the plain key. It is
    suffixed ``-ex-<hash>`` with a digest of the ``-e`` / ``--exclude``
    patterns the run was given (``discovery.exclude_cache_token``): without
    it a survey that skipped ``lib/`` would REPLACE the plain survey in the
    one directory, and a read command, which takes no ``--exclude``, would
    answer from it (WI-tisuj). Read commands look under the plain key only.
    Last, ``-scip-<hash>`` is a digest of the indexes given with
    ``--scip-index``: what each holds and where its paths start
    (``supplied_index.cache_token``).

    The fourth segment (``<analyzer_identity>``) keys on the analyzer
    surface that produces the cached output — ``__version__`` plus a
    content hash of every installed ``hypergumbo_*`` package's
    ``.py`` files. Without it, released-stable and dev-editable
    installs (or RCT arms, or post-lang-upgrade runs) share a cache
    entry and poison each other's results on the same source tree.

    Results are cached per-(repo, state, run configuration, analyzer)
    because they depend on the entire repo contents, on the user inputs
    and settings the analysis reads, AND on the specific analyzer running.

    Args:
        repo_root: Repository root path.
        extra_excludes: The run's ``--exclude`` patterns, if any.

    Returns:
        Path to the results cache directory for current state.
    """
    from . import backend_selection, supplied_index
    from .analyzer_identity import compute_analyzer_identity_hash
    from .catalogue_home import analysis_channel_token
    from .discovery import exclude_cache_token, resolve_trace_deps
    from .user_config import config_cache_token

    fingerprint = _get_repo_fingerprint(repo_root)
    state_hash = _get_repo_state_hash(repo_root)
    backends = backend_selection.resolved_backend_set(repo_root=repo_root)
    if backends:
        state_hash = f"{state_hash}-{'+'.join(backends)}"
    # ADR-0004 §"Installed dependency source": which installed dependency
    # source was traced is run configuration too. Suffixed only when something
    # is traced, so every untraced entry keeps its key.
    trace_token = resolve_trace_deps(repo_root).cache_token()
    # The user files the analysis reads outside the repository's source:
    # analysis-stage catalogue channels and the two config tiers. Each token
    # is "" when no such file exists, so those users keep their key.
    for token in (trace_token, analysis_channel_token(),
                  config_cache_token(repo_root),
                  exclude_cache_token(extra_excludes),
                  supplied_index.cache_token(repo_root)):
        if token:
            state_hash = f"{state_hash}-{token}"
    analyzer_identity = compute_analyzer_identity_hash()
    cache_base = _get_xdg_cache_base()
    cache_dir = (
        cache_base
        / fingerprint
        / "results"
        / state_hash
        / analyzer_identity
    )

    if create:
        cache_mkdir(cache_dir, parents=True, exist_ok=True)
    return cache_dir
