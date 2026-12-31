# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repository fingerprint: spec-defined hash of analyzed code state.

Implements ``AnalysisRun.repo_fingerprint`` per the ``repo_fingerprint``
entry under "Provenance field semantics" in ``docs/hypergumbo-spec.md``
The field's purpose is
**cache invalidation and provenance tracking** — every IR ``AnalysisRun`` carries
a hash identifying the exact code snapshot it analyzed, so downstream
consumers can answer "was this the same repo state?" without re-running.

## Algorithm

Two branches, selected by the presence of ``repo_root/.git``:

* **Git branch** — ``sha256(git_head + sorted([(path, sha256(content_bytes))
  for each source file in the tree]))``.
    * ``git_head``: the HEAD commit hash, so two trees with identical
      content on different commits stay distinguishable.
    * The file set is the same working-tree walk the non-git branch uses.
    * Content-hash each file by reading its bytes. The spec is explicit
      (the git branch's "Purpose" sub-bullet): the field must change when
      contents change, not just when paths change. Keying on content
      rather than mtime is what makes this function the recommended
      replacement for the legacy
      ``sketch_embeddings._get_repo_state_hash`` whose path:size:mtime
      key picks up tracker ``.ops`` mtime jitter (INV-magul).
    * **This branch used to derive a "dirty file" set from ``git status
      --porcelain``. It no longer runs git status at all, for security
      rather than tidiness.** That command executes programs the TARGET
      repo controls, demonstrated with a canary via three independent
      vectors — ``core.fsmonitor``; a bare
      ``.git/hooks/post-index-change`` (which fires with no config keys
      set, so auditing ``.git/config`` is not a mitigation); and
      ``filter.<driver>.clean`` armed by an in-tree ``.gitattributes``,
      which survived ``core.fsmonitor=false`` + ``core.hooksPath=/dev/null``
      + ``core.attributesFile=/dev/null`` + ``--literal-pathspecs`` +
      ``--no-optional-locks`` applied together. Since the attacker names
      the filter driver, no hardening list closes it. The dirty set was
      only an optimization; hashing the tree is strictly more precise.
      Pinned by ``test_repo_fingerprint.TestNoCodeExecutionFromTargetRepo``.
    * Cost: the walk reads every analyzer input in the tree, priced at
      0.12s on pretix and 1.7s on hypergumbo for the narrower v3 set,
      against analyses that run for minutes.

* **Non-git branch** — ``sha256(sorted([(path, sha256(content_bytes))
  for f in inputs]))``.

## Which files count

The field exists for cache invalidation, so it must change whenever a file
analysis reads changes, and must not change when nothing analysis reads does.
Discovery decides which files analysis walks (``discovery.FileIndex``: what
the VCS ignores, tool caches, build output and installed dependencies are left
out), so the fingerprint takes its files from the same walk. Of those, a file
counts when ``taxonomy.get_language`` names a language for it (source code,
and also ``pyproject.toml``, YAML, JSON, ``.proto``, Dockerfiles, templates and
Markdown), or when it is an input the taxonomy names no language for
(``_EXTRA_INPUT_NAMES``, ``_EXTRA_INPUT_SUFFIXES``, ``requirements*.txt``). A
lockfile that discovery leaves out and an analyzer opens by its name
(``_READ_BY_NAME``) counts beside any walked file.

Installed dependency source never counts, traced or not: the traced set is
its own part of the cache path.

hypergumbo's own output written into the tree by ``--out`` is recognised by
how it opens (``_OWN_OUTPUT``), or by its ``<stem>.slices/`` directory, and
does not count: otherwise writing a slice into the repository would discard
the analysis it was cut from. Its cache (``safety_zones.user_cache_root``) does
not count either where ``XDG_CACHE_HOME`` puts it inside the tree: each kept
result would move the key it was kept under. A sketch written as ``.md`` does count, because
nothing in it says what it is.

In both branches the input list is sorted to make order irrelevant; the
``sha256`` of the joined input is returned as a 64-char hex digest. An
empty directory returns ``sha256(b"")`` so callers can always stamp the
field without conditional logic.

## Scheme

The top-level ``repo_fingerprint_scheme`` (``identity_schemes.REPO_FINGERPRINT_SCHEME``,
currently ``hypergumbo-repofp-v4``) identifies this algorithm and its field
rendering, and any algorithm change must bump the scheme version. v2 (WI-bosog)
added the ``sha256:`` prefix to the AR-record FIELD
(:func:`compute_repo_fingerprint_field`); v3 replaced it with the scheme's own
label ``hgrepofp3:`` (``identity_schemes.REPO_FINGERPRINT_PREFIX``, derived from the
constant), with the digest unchanged (ADR-0035 §"Value labels"). The bare
digest returned by :func:`compute_repo_fingerprint` (the colon-free cache-dir
path segment) is unchanged.

v4 is the first scheme whose name goes with this algorithm: under v2 and v3 the
git branch moved from the dirty-file set to HEAD plus the tree, and only source
suffixes counted.

## Performance

Both branches read every counted file, and the digest is computed for each
command that looks for a kept analysis. The walk is discovery's, 0.15 s on
hypergumbo (4,049 files) and 0.44 s on AFFiNE (9,653). Do not call it inside a
per-file loop.
"""

from __future__ import annotations

import hashlib
import re
from .discovery import FileIndex
from .ir import RepoFingerprint
from .identity_schemes import REPO_FINGERPRINT_PREFIX
from .safety_zones import repo_inspect_git, user_cache_root
from .taxonomy import get_language
from pathlib import Path

# Files an analyzer or linker reads that the language taxonomy names no
# language for: dependency manifests (Go modules, pip requirements, Pipfile),
# MSBuild project files the .NET linkers read, and the two files that decide
# what analysis walks.
_EXTRA_INPUT_NAMES = frozenset({"go.mod", "Pipfile", ".gitignore", ".gitmodules"})
_EXTRA_INPUT_SUFFIXES = frozenset({
    ".csproj", ".fsproj", ".vbproj", ".sln", ".props", ".targets",
})
# Lockfiles discovery leaves out of the walk (they inflate line counts) and an
# analyzer opens beside the manifest.
_READ_BY_NAME = (
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "go.sum",
)

# How a map or tier file, and a slice, open: their keys are written sorted.
_OWN_OUTPUT = re.compile(
    rb'\s*\{\s*(?:"analysis_incomplete"\s*:|"feature"\s*:\s*\{\s*"edge_ids"\s*:)')
_OUTPUT_SNIFF_BYTES = 256
_SLICE_DIR_SUFFIX = ".slices"


def _is_analyzer_input(path: Path) -> bool:
    """Whether some analyzer or linker reads ``path``, a file of the walk."""
    name = path.name
    if name in _EXTRA_INPUT_NAMES or path.suffix in _EXTRA_INPUT_SUFFIXES:
        return True
    if name.startswith("requirements") and path.suffix == ".txt":
        return True
    if get_language(path) is None:
        return False
    return not (path.suffix == ".json" and _looks_like_hypergumbo_output(path))


def _looks_like_hypergumbo_output(path: Path) -> bool:
    """Whether ``path`` opens as a map, a tier file or a slice does."""
    try:
        with path.open("rb") as fh:
            head = fh.read(_OUTPUT_SNIFF_BYTES)
    except OSError:
        return False
    return _OWN_OUTPUT.match(head) is not None


def _run_git(args: list[str], cwd: Path) -> tuple[int, str]:
    """Run a git subcommand in ``cwd``, returning (rc, stdout).

    Stderr is discarded — callers only need to know whether the command
    succeeded and what it wrote to stdout. The git binary, its environment
    and the options that keep the repository's own config from starting a
    program are :func:`hypergumbo_core.safety_zones.repo_inspect_git`'s.
    """
    # WI-fasuv: routed through the repo_inspection zone so the barrier stops
    # the taint walk here and this records as a declared crossing rather than
    # a raw `subprocess` one.
    proc = repo_inspect_git(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout


# Fixed sentinel digest for files that exist but cannot be read (permission
# denied, transient I/O error, or a TOCTOU race where the file vanished
# between the directory walk and the read). §17 / WI-madal: fail open — an
# unreadable file must not abort the whole fingerprint. The file's path is
# already part of the ``(path, hash)`` pair the caller hashes, so a single
# path-independent sentinel still records *which* file was unreadable while
# keeping the fingerprint deterministic for a given unreadable-set. Readable
# repos are byte-identical to before — only unreadable files take this path.
_UNREADABLE_CONTENT_SENTINEL = hashlib.sha256(
    b"\x00hypergumbo:unreadable-file\x00"
).hexdigest()


def _hash_file_content(path: Path) -> str:
    """Return ``sha256`` of ``path``'s bytes as a 64-char hex digest.

    Returns ``_UNREADABLE_CONTENT_SENTINEL`` when the bytes cannot be read
    (``OSError`` — covers ``PermissionError`` and the ``FileNotFoundError``
    from a walk/read TOCTOU race). This is the single chokepoint both the
    git and non-git branches read through, so the fail-open guard lives
    here once rather than at each call site.
    """
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return _UNREADABLE_CONTENT_SENTINEL


def _input_files(repo_root: Path) -> list[Path]:
    """The files both branches hash, sorted: see "Which files count".

    The index is built here, with the default excludes and no locale filter,
    rather than taken from the run: the digest must be the same before a run
    installs its index and after."""
    index = FileIndex.build(repo_root, locale_excludes=[])
    installed = {root for root, _rule in index.installed_dep_roots}
    own_cache = user_cache_root().resolve()
    by_dir: dict[Path, list[Path]] = {repo_root: []}
    for path in index.all_files():
        by_dir.setdefault(path.parent, []).append(path)
    found: list[Path] = []
    for directory, files in by_dir.items():
        if directory.resolve().is_relative_to(own_cache):
            continue
        inside = [directory, *directory.parents]
        if any(d in installed or d.name.endswith(_SLICE_DIR_SUFFIX)
               for d in inside[:inside.index(repo_root)]):
            continue
        found.extend(path for path in files if _is_analyzer_input(path))
        found.extend(lock for name in _READ_BY_NAME if (lock := directory / name).is_file())
    return sorted(set(found))


def _git_head(repo_root: Path) -> str:
    """Return HEAD commit SHA, or empty string if no commits yet."""
    rc, stdout = _run_git(["rev-parse", "HEAD"], cwd=repo_root)
    if rc != 0:
        return ""
    return stdout.strip()


def _format_pairs(pairs: list[tuple[str, str]]) -> str:
    """Serialize ``(rel_path, content_hash)`` pairs for hashing.

    One pair per line, ``"<path>\\t<hash>"`` shape, joined by ``\\n``.
    The tab keeps the path / hash boundary unambiguous even if a path
    contains other whitespace.
    """
    return "\n".join(f"{p}\t{h}" for p, h in pairs)


def _compute_git_fingerprint(repo_root: Path) -> str:
    """Git branch of the algorithm (see the module docstring).

    NO LONGER USES ``git status``, and that is a security property rather
    than a refactor. Running ``git status`` with cwd inside a target repo
    executes programs that repo controls — demonstrated with a canary via
    three independent vectors: ``core.fsmonitor``, a bare
    ``.git/hooks/post-index-change`` (which fires with *no* config keys set,
    so auditing ``.git/config`` is not a mitigation), and
    ``filter.<driver>.clean`` armed by an in-tree ``.gitattributes``. The
    last of those was measured to survive ``core.fsmonitor=false``,
    ``core.hooksPath=/dev/null``, ``core.attributesFile=/dev/null``,
    ``--literal-pathspecs`` and ``--no-optional-locks`` applied together;
    suppressing it requires naming the driver, and the attacker picks the
    name. A hardening list cannot close this, so the command is gone.

    The dirty-file set was only ever an OPTIMIZATION — hash HEAD plus the
    few changed files instead of the whole tree. Hashing the working tree
    directly is strictly more precise and needs no subprocess. Measured
    cost: 0.12s on pretix, 1.7s on hypergumbo, against analyses that run for
    minutes. HEAD is still mixed in, so two trees with identical content on
    different commits stay distinguishable.
    """
    head = _git_head(repo_root)
    files = _input_files(repo_root)
    pairs = sorted(
        (str(p.relative_to(repo_root)), _hash_file_content(p))
        for p in files
    )
    payload = f"{head}\n{_format_pairs(pairs)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _compute_non_git_fingerprint(repo_root: Path) -> str:
    """Non-git branch of the algorithm (see the module docstring)."""
    files = _input_files(repo_root)
    pairs = sorted(
        (str(p.relative_to(repo_root)), _hash_file_content(p))
        for p in files
    )
    return hashlib.sha256(_format_pairs(pairs).encode("utf-8")).hexdigest()


def compute_repo_fingerprint(repo_root: Path) -> str:
    """Compute the spec-defined ``repo_fingerprint`` for ``repo_root``.

    See the module docstring for the algorithm and for how it relates to
    the ``repo_fingerprint`` entry in ``docs/hypergumbo-spec.md``. Returns
    a 64-char hex ``sha256`` digest.
    """
    repo_root = repo_root.resolve()
    if (repo_root / ".git").exists():
        return _compute_git_fingerprint(repo_root)
    return _compute_non_git_fingerprint(repo_root)


def compute_repo_fingerprint_field(repo_root: Path) -> RepoFingerprint:
    """Render the AnalysisRun ``repo_fingerprint`` FIELD value (WI-bosog).

    The bare :func:`compute_repo_fingerprint` digest doubles as a filesystem
    path segment — the analysis cache-dir ``<state_hash>`` — so it must stay
    colon-free. The AR-record provenance FIELD, however, was the lone identity
    field rendered as bare 64-hex while its siblings ``run_signature`` and
    ``config_fingerprint`` carry the ``sha256:`` scheme prefix (``sha256:<16
    hex>``). That non-uniformity meant a consumer could not strip a scheme
    prefix uniformly across the AR's identity fields. This helper stamps the
    prefix onto the FIELD while leaving the cache-dir digest untouched. The
    full 64-hex digest is retained — ``repo_fingerprint`` is a content hash of
    the code snapshot, not a derived 16-hex signature. The prefix is the
    scheme's label ``identity_schemes.REPO_FINGERPRINT_PREFIX`` (``hgrepofp<N>:``), so
    the field is ``hgrepofp<N>:<64hex>`` and reads as a repo fingerprint
    without its field name. Governed by ``identity_schemes.REPO_FINGERPRINT_SCHEME``
    (v2 added a ``sha256:`` prefix, v3 replaced it with the label).
    """
    return RepoFingerprint(REPO_FINGERPRINT_PREFIX + compute_repo_fingerprint(repo_root))
