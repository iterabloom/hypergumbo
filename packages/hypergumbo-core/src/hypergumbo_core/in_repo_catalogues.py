# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-repo catalogue data: the operator's opt-in, and what git says about each file.

ADR-0061 ruling 4. Catalogue data inside the repository being analysed -- the
catalogue keys of ``<repo>/.hypergumbo.toml`` (today ``io_primitives``) --
loads only when the operator opts in. INV-hamin is why: a repository that
ships a ``.hypergumbo.toml`` naming an overlay which grants
``module_completeness`` to its own egress module turned a real secret-to-network
flow into a clean-with-caveats verdict on a machine whose owner never agreed to
read that file, and nothing in the verdict named it.

TWO WAYS TO OPT IN, and deliberately no third:

* for one run, ``--in-repo-catalogues``;
* for one repository, a grant recorded here, under ``$XDG_STATE_HOME`` and
  keyed by the repository's RESOLVED PATH -- the shape backend trust uses
  (ADR-0045 ruling 7), for the same reason: two clones of one remote can hold
  different files, and it is the tree on disk that supplies the rows.

There is no ``config.toml`` key. ``$XDG_CONFIG_HOME`` is the directory people
sync between machines, and a setting there would be a standing grant to every
repository the operator ever clones -- the global switch the ruling refuses.

A DECLINE IS A DECISION (ADR-0045 ruling 8). :func:`read_in_repo_decision`
returns ``None`` for "never asked", so the run can say once what it did not
load, and goes quiet after the operator answers either way.

GIT STATE IS WHAT HYPERGUMBO CAN CHECK, so it is what it reports. It cannot
know who wrote a file in a working tree -- that is why the tier is named by
location -- but it can say whether the file is ``committed`` (tracked and
unchanged since HEAD), ``modified`` (tracked, changed locally) or
``untracked``. A directory that is not a git work tree tracks nothing, so its
files read ``untracked``. :func:`git_state` asks git only what it can answer
without running a program the repository names (no ``git status``), and
hashes the file itself.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from .safety_zones import repo_inspect_git, user_state_write

GIT_COMMITTED = "committed"
GIT_MODIFIED = "modified"
GIT_UNTRACKED = "untracked"

_STORE_DIRNAME = "catalogue-grants.d"


def grant_store_root(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """``$XDG_STATE_HOME/hypergumbo/catalogue-grants.d``, or the XDG default.

    A sibling of backend trust's ``trust.d``, not a member: that store holds
    grants to EXECUTE a repository's code and refuses anything else by design.
    """
    env = os.environ if environ is None else environ
    base = env.get("XDG_STATE_HOME")
    root = Path(base) if base else (home or Path.home()) / ".local" / "state"
    return root / "hypergumbo" / _STORE_DIRNAME


def _record_path(repo_root: Path, environ: Optional[Mapping[str, str]]) -> Path:
    resolved = str(Path(repo_root).resolve())
    key = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
    return grant_store_root(environ=environ) / f"{key}.json"


def record_in_repo_decision(
    repo_root: Path,
    granted: bool,
    *,
    environ: Optional[Mapping[str, str]] = None,
) -> Path:
    """Record a grant or a decline for ``repo_root``'s in-repo catalogue data."""
    path = _record_path(repo_root, environ)
    record = {"granted": granted, "repo_path": str(Path(repo_root).resolve())}
    # 0o600: which repositories an operator has agreed to take grading rules
    # from is theirs, like a trust grant.
    user_state_write(path, json.dumps(record, indent=2, sort_keys=True), private=True)
    return path


def read_in_repo_decision(
    repo_root: Path,
    *,
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[bool]:
    """``True`` granted, ``False`` declined, ``None`` never decided."""
    path = _record_path(repo_root, environ)
    if not path.is_file():
        return None
    try:
        record: Dict[str, Any] = dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):  # pragma: no cover - corrupt store
        # A corrupt store reads as NO DECISION, never as a grant.
        return None
    return bool(record.get("granted", False))


def is_inside(repo_root: Path, path: Path) -> bool:
    """Does ``path`` live inside the analysed repository?"""
    try:
        Path(path).resolve().relative_to(Path(repo_root).resolve())
    except ValueError:
        return False
    return True


def _git(repo_root: Path, *args: str) -> "tuple[int, bytes]":
    """Run git with every path taken literally (``GIT_LITERAL_PATHSPECS``: a
    file named ``:!x.yaml`` is that file, not pathspec magic); the output is
    bytes, because a path need not be UTF-8."""
    proc = repo_inspect_git(
        ["git", *args],
        cwd=repo_root, capture_output=True, check=False,
        env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
    )
    out: bytes = proc.stdout
    return proc.returncode, out


def _listed(listing: bytes, rel: bytes, oid_field: int) -> "Optional[tuple[str, str]]":
    """``(mode, object id)`` of ``rel`` in ``-z`` output of ``ls-files -s``
    (``oid_field`` 1) or ``ls-tree`` (``oid_field`` 2); ``None`` when absent."""
    for record in listing.split(b"\0"):
        meta, _, name = record.partition(b"\t")
        fields = meta.decode("ascii", errors="replace").split()
        if name == rel and len(fields) > oid_field:
            return fields[0], fields[oid_field]
    return None


def _blob_id(path: Path, mode: str, width: int) -> str:
    """The object id git would give ``path``'s bytes as a blob, raw: no clean
    filter, no end-of-line conversion. SHA-256 for a 64-digit id, else SHA-1."""
    data = os.fsencode(os.readlink(path)) if mode == "120000" else path.read_bytes()
    digest = hashlib.sha256() if width == 64 else hashlib.sha1(usedforsecurity=False)
    digest.update(b"blob %d\0" % len(data))
    digest.update(data)
    return digest.hexdigest()


#: Weakest first: a chain of links is as trusted as its weakest entry.
_STATE_RANK = {GIT_UNTRACKED: 0, GIT_MODIFIED: 1, GIT_COMMITTED: 2}

#: Links followed before a chain reads as a loop (the kernel's own bound).
_MAX_HOPS = 40


def git_state(repo_root: Path, path: Path) -> str:
    """``committed``, ``modified`` or ``untracked`` for a file in the repo.

    Tracked means in the index (``ls-files -s --error-unmatch``). Committed
    means the index entry equals HEAD's (``ls-tree HEAD``) and the file's
    bytes hash to that blob. NO ``git status``: it compares the work tree
    with the index through the clean filter the repository's
    ``.gitattributes`` names, and the repository picks the filter's name,
    so no option keeps it from running (``safety_zones.repo_inspect_git``).
    What that changes: the bytes are hashed raw, so a file whose working copy
    differs from its blob only by what a filter or end-of-line conversion
    undoes (a Git LFS pointer, ``core.autocrlf``) reads ``modified`` where
    ``git status`` said clean; and a change of the executable bit alone reads
    ``committed``.

    THE LABEL DESCRIBES THE BYTES THAT WERE LOADED. The loader follows
    symbolic links, so the answer is the weakest state (untracked, then
    modified, then committed) of every entry on the way: the path named,
    each link it passes through and the file at the end, each judged as
    itself (a link by its own target text, against its own index entry).
    A committed link to an untracked or modified file reads ``untracked`` or
    ``modified``; an untracked link to a committed file reads
    ``untracked``. A link whose target lies outside the repository, or a
    chain that does not end (a loop, more than 40 links), reads
    ``untracked``: nothing there is the repository's committed text. (The
    caller, ``verify_claims.catalogue_tiers``, asks only about a catalogue
    whose resolved path is inside the repository, so a link out of it is
    labelled by that tier rule before this is reached.) A work-tree entry of
    another type than the index's (a link where a file was, a directory, a
    FIFO) is ``modified``, as git calls a typechange. A gitlink reads
    ``modified``; git compares the submodule's commit, which this does not
    read.
    """
    root = Path(repo_root).resolve()
    asked = Path(path)
    entry = asked.parent.resolve() / asked.name
    weakest = GIT_COMMITTED
    seen: set[Path] = set()
    while True:
        if entry in seen or len(seen) >= _MAX_HOPS:
            return GIT_UNTRACKED
        seen.add(entry)
        try:
            entry.relative_to(root)
        except ValueError:
            return GIT_UNTRACKED
        state = _entry_state(root, entry)
        if _STATE_RANK[state] < _STATE_RANK[weakest]:
            weakest = state
        if not entry.is_symlink():
            return weakest
        hop = entry.parent / os.readlink(entry)
        entry = hop.parent.resolve() / hop.name


def _entry_state(root: Path, target: Path) -> str:
    """The state of the one entry ``target`` (a link is not followed)."""
    rel = target.relative_to(root).as_posix()
    rc, staged = _git(root, "ls-files", "-s", "-z", "--error-unmatch", "--", rel)
    if rc != 0:
        return GIT_UNTRACKED
    _, committed = _git(root, "ls-tree", "-z", "HEAD", "--", rel)
    index = _listed(staged, os.fsencode(rel), 1)
    if index is None or index != _listed(committed, os.fsencode(rel), 2):
        return GIT_MODIFIED
    mode, oid = index
    link = mode == "120000"
    if link != target.is_symlink() or not (link or target.is_file()):
        return GIT_MODIFIED
    try:
        same = _blob_id(target, mode, len(oid)) == oid
    except OSError:  # pragma: no cover - the catalogue was just read from this path
        same = False
    return GIT_COMMITTED if same else GIT_MODIFIED

