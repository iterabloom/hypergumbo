# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the files on disk say that a commit does not: which files, which lines.

NOT ``git diff``. Comparing the work tree with a commit through git runs the
clean filter that the repository's ``.gitattributes`` and ``.git/config`` name,
so a repository could start a program of its choice
(``safety_zones.repo_inspect_git``). Here git is asked only for what the commit
holds: ``ls-tree`` gives each file's blob id, the same hash is computed over the
file on disk, and ``show`` gives the old text of those that differ. ``difflib``
compares the two. A file checked out with other line ends than it was committed
with is the same file.

WHICH FILES. Those the survey would read (:class:`discovery.FileIndex`, so an
ignored, untracked file is not a change), and the source files the commit has
and the disk has not. A renamed file is one deleted and one added;
:mod:`commands.impact_change` recognises a definition that moved by its name.

THE COMMIT. :func:`changes_since` compares with the point where ``HEAD`` left
``since``, so that what was merged into ``main`` after a branch was cut is not
taken for a change of the branch. For ``HEAD`` that is ``HEAD`` itself.
"""
from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Sequence

from .discovery import DEFAULT_EXCLUDES, FileIndex, _repo_git, is_excluded
from .taxonomy import SOURCE_EXTENSIONS

ADDED, EDITED, DELETED = "added", "edited", "deleted"

#: Old files asked of git in one command, well below any limit on its length.
_PER_COMMAND = 200


class ChangesError(Exception):
    """The commit cannot be read; the message says why."""


@dataclass(frozen=True)
class ChangedFile:
    """A file that differs from the commit, by its path from the root asked about.

    ``lines`` are the ranges of the file on disk that are new or rewritten.
    ``gaps`` are the lines after which something was only taken out, 0 for the
    top. ``old`` and ``new`` are the texts, ``None`` where there is none.
    """

    path: str
    status: str
    lines: tuple[tuple[int, int], ...]
    gaps: tuple[int, ...]
    old: bytes | None
    new: bytes | None
    #: Whether any line of the old text is gone.
    lost_lines: bool


@dataclass(frozen=True)
class Changes:
    """The commit compared with (its full id), and the files that differ, by path."""

    commit: str
    files: tuple[ChangedFile, ...]


def _git(root: Path, *args: str) -> bytes:
    answer = _repo_git(root, list(args))
    if answer is None or answer[0] != 0:
        raise ChangesError(f"git cannot read {root}: is it a git repository with a commit?")
    return answer[1]


def _commit(root: Path, since: str) -> str:
    """The id of the commit where ``HEAD`` left ``since``."""
    _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    answer = _repo_git(root, [
        "rev-parse", "--verify", "--quiet", "--end-of-options", f"{since}^{{commit}}"])
    if answer is None or answer[0] != 0:
        raise ChangesError(f"'{since}' names no commit here.")
    named = answer[1].decode().split()[-1]
    # ``A...B`` is written as A, B and, each after a ``^``, where they parted.
    both = _git(root, "rev-parse", f"{named}...HEAD").decode().split()
    parted = [word[1:] for word in both if word.startswith("^")]
    if not parted:
        raise ChangesError(f"'{since}' and HEAD have no commit in common.")
    return parted[0]


def _committed(root: Path, commit: str) -> dict[str, tuple[str, int]]:
    """``path -> (blob id, size)`` of the commit's files below ``root``. A tree
    made by hand can hold a path that leads out of it; such a file is left out."""
    found: dict[str, tuple[str, int]] = {}
    for entry in _git(root, "ls-tree", "-r", "-l", "-z", commit).split(b"\0"):
        about, _tab, name = entry.partition(b"\t")
        words = about.split()
        if len(words) == 4 and words[1] == b"blob" and words[0] != b"120000":
            path = name.decode("utf-8", "surrogateescape")
            if not path.startswith("/") and ".." not in path.split("/"):
                found[path] = words[2].decode(), int(words[3])
    return found


def _blob_id(text: bytes, like: str) -> str:
    """The id git gives ``text``, by the hash the repository uses (``like``)."""
    data = b"blob %d\0" % len(text) + text
    return (
        hashlib.sha256(data) if len(like) == 64
        else hashlib.sha1(data, usedforsecurity=False)
    ).hexdigest()


def _old_texts(
    root: Path, commit: str, wanted: Sequence[str], held: dict[str, tuple[str, int]],
) -> dict[str, bytes]:
    """The commit's text of ``wanted``: one ``show`` writes many blobs in a
    row, and ``ls-tree`` has said how long each is."""
    texts = {}
    for at in range(0, len(wanted), _PER_COMMAND):
        some = wanted[at:at + _PER_COMMAND]
        data = _git(root, "show", *(held[path][0] for path in some))
        if len(data) != sum(held[path][1] for path in some):
            raise ChangesError(f"git did not return the files of {commit[:12]} whole.")
        start = 0
        for path in some:
            texts[path] = data[start:start + held[path][1]]
            start += held[path][1]
    return texts


def changed_lines(
    old: bytes, new: bytes,
) -> tuple[tuple[tuple[int, int], ...], tuple[int, ...], bool]:
    """``lines`` and ``gaps`` of :class:`ChangedFile`, and whether ``old`` lost
    a line. A change of blank lines alone says nothing and is left out."""
    a, b = (
        [line.rstrip() for line in text.decode("utf-8", "replace").splitlines()]
        for text in (old, new)
    )
    # What both begin and end with is most of a file, and the matcher is slow.
    first = 0
    while first < min(len(a), len(b)) and a[first] == b[first]:
        first += 1
    last = 0
    while last < min(len(a), len(b)) - first and a[-1 - last] == b[-1 - last]:
        last += 1
    middle = a[first:len(a) - last], b[first:len(b) - last]
    lines: list[tuple[int, int]] = []
    gaps: list[int] = []
    lost = False
    for tag, a0, a1, b0, b1 in difflib.SequenceMatcher(None, *middle, autojunk=False).get_opcodes():
        if tag == "equal" or not (any(middle[0][a0:a1]) or any(middle[1][b0:b1])):
            continue
        lost = lost or a1 > a0
        if b1 > b0:
            lines.append((first + b0 + 1, first + b1))
        else:
            gaps.append(first + b0)
    return tuple(lines), tuple(gaps), lost


def _was_read(root: Path, path: str) -> bool:
    """Whether a file the disk no longer has was one the survey would read."""
    patterns = (p for patterns in SOURCE_EXTENSIONS.values() for p in patterns)
    return any(map(PurePosixPath(path).match, patterns)) and not is_excluded(root / path, root)


def changes_since(root: Path, since: str) -> Changes:
    """The files under ``root`` that differ from where ``HEAD`` left ``since``."""
    commit = _commit(root, since)
    held = _committed(root, commit)
    on_disk: dict[str, bytes] = {}
    for file in FileIndex.build(root, excludes=list(DEFAULT_EXCLUDES)).all_files():
        path = file.relative_to(root).as_posix()
        try:
            text = file.read_bytes()
        except OSError:
            continue  # the survey cannot read it either, and says so
        if path not in held or held[path][0] not in {
            _blob_id(text, held[path][0]), _blob_id(text.replace(b"\r\n", b"\n"), held[path][0]),
        }:
            on_disk[path] = text
    gone = [path for path in held if not (root / path).exists() and _was_read(root, path)]
    edited = [path for path in on_disk if path in held]
    old = _old_texts(root, commit, [*edited, *gone], held)
    files = [ChangedFile(path, DELETED, (), (), old[path], None, True) for path in gone]
    for path, text in on_disk.items():
        if path not in old:
            whole = ((1, max(1, len(text.splitlines()))),)
            files.append(ChangedFile(path, ADDED, whole, (), None, text, False))
            continue
        lines, gaps, lost = changed_lines(old[path], text)
        files.append(ChangedFile(path, EDITED, lines, gaps, old[path], text, lost))
    return Changes(commit, tuple(sorted(files, key=lambda file: file.path)))
