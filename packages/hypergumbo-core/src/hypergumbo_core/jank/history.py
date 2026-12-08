# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read a repository's history along the first parent, one record per changed file.

ONE GIT PASS. ``git log --first-parent --diff-merges=first-parent -M --raw
--numstat -z --reverse`` gives, per commit, the raw diff lines (status letter,
modes, rename similarity) and the numstat lines (lines added and deleted).
The two are paired by the file's path after the commit. ``-z`` keeps every
path verbatim (no quoting), so a path may hold spaces, tabs or newlines.

WHY THE FIRST PARENT (ADR-0065 §3). On a merge, the diff is taken against the
first parent: the branch's work arrives as one change on the line being read.
Following every parent would count a merged branch's lines twice. Only along
the first parent does adding up ``added - deleted`` per path rebuild every
file's size exactly, which is what lets :mod:`.space` normalise by size at the
time without checking anything out.

THE FOUR-WAY SPLIT (ADR-0065 §4). Each file record splits its ``added +
deleted`` lines into exactly one of new code (the commit creates the file),
churn (the file existed: modified, type-changed, or renamed with edits), or a
whole-file deletion. A rename at 100% similarity has 0 added and 0 deleted,
so it contributes nothing. Binary files and submodule links have no line
counts and take part in no sum; they are kept with ``binary`` set so nothing
disappears without trace. Because every line lands in exactly one part, new
code + churn + whole-file deletion equals the commit's numstat total by
construction.

TIME is the committer timestamp: when the change reached the line being read.
There are NO author fields: no view needs them (ADR-0065 §3).

A PARTIAL CLONE (``git clone --filter=blob:none``) has none of the file
contents of earlier commits, and git cannot download them here: the git
wrapper forbids every transport, since analysis makes no network request
(``safety_zones.repo_inspect_git``). When a read fails and the repository's
configuration names a promisor remote, :class:`HistoryError` keeps git's own
error and adds, in words, that the repository may be such a clone and how
to download the contents: the fixed command ``git fetch --refetch
--no-filter``, run inside it, and only for a clone whose remotes the user
trusts, since a fetch starts what the repository's configuration names
(``ext::`` URLs, ``uploadpack``, ``core.sshCommand``). Nothing the
repository wrote goes into that advice: not a remote's name (a subsection
may hold ``$(...)``), not a URL, not a configuration value, so pasting it
runs no command the repository chose. The check is made after the failure
and returns only whether such a key is set (``remote.<name>.promisor``
true, or ``extensions.partialclone`` non-empty), never the key's text, so a
partial clone whose contents are all present (fetched since) reads like any
other, and a failure with another cause keeps git's words in front. What
jank prints of git's error, and every repository value in its report, goes
through :func:`hypergumbo_core.terminal_text.visible` at the print.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..safety_zones import repo_inspect_git

# The header marks the start of each commit's block. A NUL-split token equal
# to it could only come from a path that starts with these bytes AND follows
# the layout below, which git never emits for a path.
_HEADER = b"hgjank "
LOG_ARGS = (
    "log", "--first-parent", "--diff-merges=first-parent", "-M", "--raw",
    "--numstat", "-z", "--reverse", "--no-color", "--format=%x00hgjank %H %ct",
)
_GITLINK_MODE = b"160000"
# Status letters git can print for a first-parent diff without -C. Anything
# else (``X``, ``U``) is read as a modification of an existing file.
_KNOWN_STATUS = frozenset("ADMRT")


class HistoryError(Exception):
    """git could not give a history (not a repository, no commits, git missing)."""


@dataclass(frozen=True)
class FileChange:
    """One file in one commit. ``added``/``deleted`` are ``None`` for a binary file.

    ``status`` is one of ``A`` (created), ``M`` (modified), ``T`` (type
    changed), ``R`` (renamed; ``old_path`` and ``similarity`` set) or ``D``
    (deleted).
    """

    path: str
    old_path: Optional[str]
    status: str
    similarity: Optional[int]
    added: Optional[int]
    deleted: Optional[int]
    binary: bool

    @property
    def lines(self) -> int:
        """``added + deleted``; 0 for a binary file."""
        if self.added is None or self.deleted is None:
            return 0
        return self.added + self.deleted

    @property
    def new_code(self) -> int:
        """Lines of a file this commit creates."""
        return self.lines if self.status == "A" else 0

    @property
    def churn(self) -> int:
        """Lines added and deleted in a file that already existed."""
        return self.lines if self.status in ("M", "T", "R") else 0

    @property
    def deleted_file(self) -> int:
        """Lines of a file this commit removes."""
        return self.lines if self.status == "D" else 0


@dataclass(frozen=True)
class Commit:
    """One commit on the first-parent line: its SHA, committer time and files."""

    sha: str
    time: int
    files: tuple[FileChange, ...]


def _path(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _count(raw: bytes) -> Optional[int]:
    return None if raw == b"-" else int(raw)


@dataclass
class _Raw:
    status: str
    similarity: Optional[int]
    old_path: Optional[str]
    gitlink: bool


def _finish(sha: str, time: int, raws: dict[str, _Raw],
            counts: dict[str, tuple[Optional[int], Optional[int]]]) -> Commit:
    files = []
    for path, raw in raws.items():
        added, deleted = counts.get(path, (None, None))
        binary = raw.gitlink or added is None or deleted is None
        files.append(FileChange(
            path=path, old_path=raw.old_path, status=raw.status,
            similarity=raw.similarity,
            added=None if binary else added, deleted=None if binary else deleted,
            binary=binary,
        ))
    return Commit(sha=sha, time=time, files=tuple(files))


def parse_log(data: bytes) -> list[Commit]:
    """Parse the output of ``git`` with :data:`LOG_ARGS` into commits, oldest first."""
    tokens = data.split(b"\x00")
    commits: list[Commit] = []
    sha: Optional[str] = None
    time = 0
    raws: dict[str, _Raw] = {}
    counts: dict[str, tuple[Optional[int], Optional[int]]] = {}
    i = 0
    while i < len(tokens):
        token = tokens[i].lstrip(b"\n")
        if token.startswith(_HEADER):
            if sha is not None:
                commits.append(_finish(sha, time, raws, counts))
            _, sha_bytes, time_bytes = token.split(b" ")
            sha, time = sha_bytes.decode(), int(time_bytes)
            raws, counts = {}, {}
            i += 1
        elif token.startswith(b":"):
            old_mode, new_mode, _, _, status = token[1:].split(b" ")
            letter = chr(status[0])
            similarity = int(status[1:]) if len(status) > 1 else None
            old_path: Optional[str] = None
            if letter == "R":
                old_path, path = _path(tokens[i + 1]), _path(tokens[i + 2])
                i += 3
            else:
                path = _path(tokens[i + 1])
                i += 2
            raws[path] = _Raw(
                status=letter if letter in _KNOWN_STATUS else "M",
                similarity=similarity if letter == "R" else None,
                old_path=old_path,
                gitlink=_GITLINK_MODE in (old_mode, new_mode),
            )
        elif token:
            added, deleted, path_bytes = token.split(b"\t", 2)
            if path_bytes:
                path = _path(path_bytes)
                i += 1
            else:  # a rename: the old and new paths follow as their own tokens
                path = _path(tokens[i + 2])
                i += 3
            counts[path] = (_count(added), _count(deleted))
        else:
            i += 1
    if sha is not None:
        commits.append(_finish(sha, time, raws, counts))
    return commits


def run_git(repo: Path, *args: str) -> bytes:
    """Run a read-only ``git`` command in ``repo``; raise :class:`HistoryError` on failure."""
    try:
        # ``repo`` is the directory the user named, so a bare repository
        # there is read (``safe.bareRepository=explicit`` refuses one git
        # only finds).
        proc = repo_inspect_git(
            ["git", "-C", str(repo), *args], capture_output=True, check=False,
            named_by_user=True,
        )
    except OSError as exc:
        raise HistoryError(f"cannot run git: {exc}") from exc
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", errors="replace").strip()
        message = message or f"git {args[0]} failed with exit {proc.returncode}"
        if _names_a_promisor(repo):
            message += (
                "\nThis repository's configuration names a promisor remote, so it may be a "
                "partial clone (made with --filter): its history then refers to file "
                "contents that were never downloaded, and hypergumbo does not let git "
                "download them, because analysis makes no network request. If you made "
                "this clone and trust its remotes, run `git fetch --refetch --no-filter` "
                "inside it to download them (a fetch starts the programs the repository's "
                "configuration names), or run jank on a clone made without --filter.")
        raise HistoryError(message)
    out: bytes = proc.stdout
    return out


def _names_a_promisor(repo: Path) -> bool:
    """Whether the repository's configuration names a promisor remote.

    ``remote.<name>.promisor = true`` marks one (git 2.x); a clone made by an
    older git names it as ``extensions.partialclone = <name>`` instead. Only
    the answer is returned: the name is the repository's text.
    """
    try:
        proc = repo_inspect_git(
            ["git", "-C", str(repo), "config", "-z", "--get-regexp",
             r"^(remote\..*\.promisor|extensions\.partialclone)$"],
            capture_output=True, check=False, named_by_user=True,
        )
    except OSError:  # pragma: no cover - git ran a moment ago for the failed read
        return False
    listed: bytes = proc.stdout
    # ``-z``: each entry is ``key LF value NUL``, since a remote's name (a
    # subsection) may hold spaces.
    for entry in listed.decode("utf-8", errors="replace").split("\0"):
        key, _, value = entry.partition("\n")
        if key == "extensions.partialclone" and value:
            return True
        if key.startswith("remote.") and value.lower() == "true":
            return True
    return False


def read_history(repo: Path) -> list[Commit]:
    """Every commit on HEAD's first-parent line, oldest first."""
    return parse_log(run_git(repo, *LOG_ARGS))


# Peeled values (``*``) are an annotated tag's commit; a lightweight tag
# names its commit directly and leaves them empty.
_TAG_FORMAT = (
    "--format=%(refname:short)%00%(objectname)%00%(*objectname)"
    "%00%(committerdate:unix)%00%(*committerdate:unix)"
)


def read_tags(repo: Path, pattern: str, line: set[str]) -> list[tuple[str, int, bool]]:
    """``(name, commit time, on the line)`` for each tag reachable from HEAD matching ``pattern``.

    ``pattern`` is a ``git for-each-ref`` pattern under ``refs/tags/``
    (``v*``). ``line`` is the set of first-parent SHAs; a tag whose commit
    is not in it is not on the line.
    """
    out = run_git(repo, "for-each-ref", "--merged", "HEAD", _TAG_FORMAT,
                  f"refs/tags/{pattern}")
    tags = []
    for row in out.decode("utf-8", errors="surrogateescape").splitlines():
        name, sha, peeled_sha, time, peeled_time = row.split("\x00")
        commit, when = (peeled_sha, peeled_time) if peeled_sha else (sha, time)
        tags.append((name, int(when), commit in line))
    return tags
