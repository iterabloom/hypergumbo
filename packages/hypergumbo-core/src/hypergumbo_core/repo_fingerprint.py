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

## Which files count (repofp-v4)

The field exists for cache invalidation, so it must change whenever any
file an analyzer or linker reads changes, and must not change when
nothing analysis reads changes. A file counts when:

* ``taxonomy.get_language`` names a language for it. That covers source
  code and also everything else hypergumbo analyses: ``pyproject.toml``,
  ``setup.cfg``, YAML, JSON, ``.proto``, Dockerfiles, templates and
  Markdown; or
* it is one of the inputs the taxonomy names no language for: ``go.mod``,
  ``go.sum``, ``.gitignore``, ``Pipfile``, ``requirements*.txt`` and the
  MSBuild project files (``.csproj``, ``.fsproj``, ``.vbproj``, ``.sln``,
  ``.props``, ``.targets``).

Excluded: anything under ``.git``, ``__pycache__``, ``node_modules``,
``.venv`` or ``venv``; hypergumbo's own output written into the tree by
``--out``, recognised by content rather than by extension (a ``.json`` whose
first bytes hold the ``"analysis_incomplete"`` key every map and tier file
starts with, sorted keys being part of the output contract), and anything
under a ``<stem>.slices/`` handler-slice directory. Recognising output by
content is what lets ``.json`` count as an input at all: an extension rule
would either drop every JSON schema and manifest or re-pollute the key on
each run that writes its map into the repository.

v3 counted only 18 source-code suffixes, so editing ``pyproject.toml``, a
YAML catalogue or an Ansible playbook served stale cached results.
Sketches written into the tree as ``.md`` still count, because Markdown is
an analysed language and a sketch file has no content marker.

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

v4 (ADR-0068) widened the file set to every analyzer input as described
above and settles INV-pamum: v3 had already moved the git branch from the
``git status`` dirty-file set to hashing HEAD plus the whole tree without a
bump, so the v4 bump is the first scheme that names the algorithm in use.
The bare digest's shape is unchanged; its value changes for any tree holding
a file v3 skipped.

## Performance

Both branches read every analyzer input in the tree, which can be slow on
large repos. The v4 set over hypergumbo itself is 3,466 files: 0.1 s to
walk and 0.31 s to hash (2026-12-16, one run), against analyses that run
for minutes; v3 was measured at 0.12s (pretix) and 1.7s (hypergumbo, 1087
files) on another machine. The git
branch was previously ~0.01s because it hashed only the dirty set; that
optimization is gone deliberately (see the security note above) and the
cost was priced before taking it. The function is intended to run once
per analysis and the result cached by the caller; do not call it inside
per-file hot loops.
"""

from __future__ import annotations

import hashlib
import os
from .ir import RepoFingerprint
from .identity_schemes import REPO_FINGERPRINT_PREFIX
from .safety_zones import repo_inspect_git
from .taxonomy import get_language
from pathlib import Path

# Directory names never walked. Mirrors the analyzer file-discovery
# convention: these hold tooling state and vendored installs, not the
# repository's own inputs.
_EXCLUDED_DIR_NAMES = frozenset({
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
})

# Files an analyzer or linker reads that the language taxonomy names no
# language for: dependency manifests and lock lists (Go modules, pip
# requirements, Pipfile), MSBuild project files the .NET linkers read, and
# ``.gitignore``, which decides which files analysis walks at all.
_EXTRA_INPUT_NAMES = frozenset({"go.mod", "go.sum", ".gitignore", "Pipfile"})
_EXTRA_INPUT_SUFFIXES = frozenset({
    ".csproj", ".fsproj", ".vbproj", ".sln", ".props", ".targets",
})

# hypergumbo's own output, written into the tree by ``--out``: a behavior map
# or tier file is a JSON object whose sorted keys start with
# ``analysis_incomplete``, and handler slices go under ``<stem>.slices/``.
# Counting them would change the key on every run (ADR-0068).
_OUTPUT_SNIFF_BYTES = 256
_OUTPUT_MARKER = b'"analysis_incomplete"'
_SLICE_DIR_SUFFIX = ".slices"


def _is_analyzer_input(path: Path) -> bool:
    """True when some analyzer or linker can read ``path`` (repofp-v4).

    Taxonomy-classified files (every language hypergumbo analyses, which
    includes manifests, configs, schemas, templates and docs), plus the
    extras above, minus hypergumbo's own output.
    """
    name = path.name
    if name in _EXTRA_INPUT_NAMES or path.suffix in _EXTRA_INPUT_SUFFIXES:
        return True
    if name.startswith("requirements") and path.suffix == ".txt":
        return True
    if get_language(path) is None:
        return False
    if path.suffix == ".json" and _looks_like_hypergumbo_output(path):
        return False
    return True


def _looks_like_hypergumbo_output(path: Path) -> bool:
    """True when ``path`` opens like a hypergumbo behavior map or tier file."""
    try:
        with path.open("rb") as fh:
            head = fh.read(_OUTPUT_SNIFF_BYTES)
    except OSError:
        return False
    return _OUTPUT_MARKER in head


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


def _iter_non_git_files(repo_root: Path) -> list[Path]:
    """Walk ``repo_root`` for the analyzer inputs both branches hash.

    Returns the sorted list of regular files under ``repo_root`` that
    :func:`_is_analyzer_input` accepts, never descending into a directory
    named in ``_EXCLUDED_DIR_NAMES`` or a ``<stem>.slices`` output directory.
    """
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [
            d for d in dirnames
            if d not in _EXCLUDED_DIR_NAMES
            and not d.endswith(_SLICE_DIR_SUFFIX)
        ]
        base = Path(dirpath)
        for name in filenames:
            p = base / name
            if p.is_file() and _is_analyzer_input(p):
                out.append(p)
    out.sort()
    return out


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
    """Git branch of the algorithm (see the module docstring; INV-pamum).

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
    files = _iter_non_git_files(repo_root)
    pairs = sorted(
        (str(p.relative_to(repo_root)), _hash_file_content(p))
        for p in files
    )
    payload = f"{head}\n{_format_pairs(pairs)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _compute_non_git_fingerprint(repo_root: Path) -> str:
    """Non-git branch of the algorithm (see the module docstring)."""
    files = _iter_non_git_files(repo_root)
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
