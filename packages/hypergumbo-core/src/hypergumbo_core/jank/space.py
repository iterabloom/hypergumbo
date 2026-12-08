# SPDX-License-Identifier: AGPL-3.0-or-later
"""Replay the history to know every file's size and package at every commit.

SIZE WITHOUT CHECKOUTS. Along the first parent, a file's size after a commit
is its size before plus ``added - deleted``, and a rename carries the size to
the new path. Replaying :mod:`.history` from the first commit therefore gives
every text file's line count at every commit, exactly; at HEAD it equals the
number of lines git counts for the file. A binary file is present with size 0.

THE PACKAGE KEY (ADR-0065 §5). A file belongs to the nearest directory, its
own or an ancestor, that holds an ``__init__.py`` at that commit: a Python
package, nested packages being rows of their own. A file under no such
directory belongs to its directory path cut to ``depth`` parts (``.`` for
the root). Which directories hold an ``__init__.py`` is known from the
replayed file set, so the key needs no checkout either. When an
``__init__.py`` appears or goes, the files under that directory are re-keyed
and their sizes move with them.

Which key a change is charged to: a deletion to the key its path had before
the commit, everything else to the key its path has after it.

LINEAGE. In one commit, the lines that renames carry from package A to
package B, as a share of A's size before the commit, make an edge A -> B when
the share reaches :data:`EDGE_SHARE`. The edge is a **move** that joins A's
history into B's row only when it is the commit's one edge out of A, carries
at least :data:`MOVE_SHARE`, leaves A with no files, B had no files before,
and no other package sends B an edge in that commit. Every other edge (a
split, a merge, a partial move) is recorded and joins nothing: no history is
attributed silently to one side. A package name reused after its move starts
a row of its own (:meth:`Rows.row` reads the move's commit index).

Both shares are untuned: they are set so that fixture repositories with a
known move, split and merge come out right, and ADR-0065 leaves them to be
tuned on real histories.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from posixpath import dirname
from typing import Iterable, Optional

from .history import Commit

EDGE_SHARE = 0.25
MOVE_SHARE = 0.5
DEFAULT_DEPTH = 2
_INIT = "__init__.py"


@dataclass(frozen=True)
class LineageEdge:
    """Package ``source`` sent ``share`` of its lines to ``target`` in one commit."""

    source: str
    target: str
    commit: str
    index: int
    share: float
    joined: bool


@dataclass
class Replay:
    """What replaying a history found.

    ``keys[i][j]`` is the package key charged for file ``j`` of commit ``i``.
    ``snapshots[i]`` is every package's size after commit ``i`` (``-1``:
    before the first commit), for the indices asked for. ``sizes`` and
    ``file_keys`` are per path at the last commit.
    """

    keys: list[tuple[str, ...]]
    edges: list[LineageEdge]
    snapshots: dict[int, dict[str, int]]
    sizes: dict[str, int]
    file_keys: dict[str, str]
    first_seen: dict[str, int] = field(default_factory=dict)


def _ancestors(directory: str) -> Iterable[str]:
    """``directory`` and each directory above it, the root as ``""``."""
    while True:
        yield directory
        if not directory:
            return
        directory = dirname(directory)


def fallback_key(path: str, depth: int) -> str:
    """The directory of ``path`` cut to ``depth`` parts; ``.`` for a root file."""
    parts = path.split("/")[:-1][:depth]
    return "/".join(parts) if parts else "."


class _State:
    def __init__(self, depth: int) -> None:
        self.depth = depth
        self.size: dict[str, int] = {}
        self.key: dict[str, str] = {}
        self.inits: set[str] = set()
        self.pkg_size: Counter[str] = Counter()
        self.pkg_files: Counter[str] = Counter()

    def key_for(self, path: str) -> str:
        for directory in _ancestors(dirname(path)):
            if directory in self.inits:
                return directory or "."
        return fallback_key(path, self.depth)

    def remove(self, path: str) -> int:
        size = self.size.pop(path)
        key = self.key.pop(path)
        self.pkg_size[key] -= size
        self.pkg_files[key] -= 1
        if path.rsplit("/", 1)[-1] == _INIT:
            self.inits.discard(dirname(path))
            self._rekey(dirname(path))
        return size

    def add(self, path: str, size: int) -> None:
        if path.rsplit("/", 1)[-1] == _INIT:
            self.inits.add(dirname(path))
            self._rekey(dirname(path))
        key = self.key_for(path)
        self.size[path] = size
        self.key[path] = key
        self.pkg_size[key] += size
        self.pkg_files[key] += 1

    def resize(self, path: str, size: int) -> None:
        key = self.key[path]
        self.pkg_size[key] += size - self.size[path]
        self.size[path] = size

    def _rekey(self, directory: str) -> None:
        prefix = f"{directory}/" if directory else ""
        for path in [p for p in self.key if p.startswith(prefix)]:
            new = self.key_for(path)
            old = self.key[path]
            if new != old:
                self.key[path] = new
                self.pkg_size[old] -= self.size[path]
                self.pkg_files[old] -= 1
                self.pkg_size[new] += self.size[path]
                self.pkg_files[new] += 1

    def sizes(self) -> dict[str, int]:
        return {k: v for k, v in self.pkg_size.items() if self.pkg_files[k] > 0}


def _lineage(index: int, commit: Commit, moved: dict[tuple[str, str], int],
             before_size: dict[str, int], before_files: dict[str, int],
             state: _State) -> list[LineageEdge]:
    edges: list[tuple[str, str, float]] = []
    for (source, target), lines in sorted(moved.items()):
        # ``moved`` holds only positive line counts of files keyed ``source``
        # before the commit, so ``source`` had at least that many lines.
        share = lines / before_size[source]
        if share >= EDGE_SHARE:
            edges.append((source, target, share))
    out_of = Counter(e[0] for e in edges)
    into = Counter(e[1] for e in edges)
    result = []
    for source, target, share in edges:
        joined = (
            out_of[source] == 1 and into[target] == 1 and share >= MOVE_SHARE
            and state.pkg_files[source] == 0 and before_files.get(target, 0) == 0
        )
        result.append(LineageEdge(
            source=source, target=target, commit=commit.sha, index=index,
            share=round(share, 4), joined=joined,
        ))
    return result


def replay(commits: list[Commit], *, depth: int = DEFAULT_DEPTH,
           snapshot_at: Iterable[int] = ()) -> Replay:
    """Replay ``commits`` (oldest first), taking package sizes after the asked indices."""
    state = _State(depth)
    wanted = set(snapshot_at)
    snapshots: dict[int, dict[str, int]] = {}
    if -1 in wanted:
        snapshots[-1] = {}
    keys: list[tuple[str, ...]] = []
    edges: list[LineageEdge] = []
    first_seen: dict[str, int] = {}
    for index, commit in enumerate(commits):
        moved: dict[tuple[str, str], int] = defaultdict(int)
        before_size = dict(state.pkg_size)
        before_files = dict(state.pkg_files)
        charged: list[Optional[str]] = [None] * len(commit.files)
        renamed_from: dict[str, tuple[str, int]] = {}
        # Removals first (deletions, rename sources), keyed as they were
        # BEFORE the commit: every key is read before any file leaves, since
        # an ``__init__.py`` leaving re-keys the files under it.
        leaving = [c.path if c.status == "D" else c.old_path for c in commit.files
                   if c.status in ("D", "R")]
        before_key = {p: state.key[p] for p in leaving if p is not None and p in state.key}
        for j, change in enumerate(commit.files):
            if change.status == "D" and change.path in state.size:
                charged[j] = before_key[change.path]
                state.remove(change.path)
            elif change.status == "R" and change.old_path in state.size:
                old_key = before_key[change.old_path]
                renamed_from[change.path] = (old_key, state.remove(change.old_path))
        # Then additions and edits, keyed as they are after the commit.
        for change in commit.files:
            if change.status == "D":
                continue
            delta = 0 if change.binary else (change.added or 0) - (change.deleted or 0)
            if change.status == "R":
                old_key, carried = renamed_from.get(change.path, ("", 0))
                state.add(change.path, max(carried + delta, 0))
                if carried and old_key and old_key != state.key[change.path]:
                    moved[(old_key, state.key[change.path])] += carried
            elif change.path in state.size:
                state.resize(change.path, max(state.size[change.path] + delta, 0))
            else:
                state.add(change.path, max(delta, 0))
        for j, change in enumerate(commit.files):
            if charged[j] is None:
                charged[j] = state.key.get(change.path) or state.key_for(change.path)
        keys.append(tuple(k or "." for k in charged))
        for key in set(keys[-1]):
            first_seen.setdefault(key, index)
        edges.extend(_lineage(index, commit, moved, before_size, before_files, state))
        if index in wanted:
            snapshots[index] = state.sizes()
    return Replay(
        keys=keys, edges=edges, snapshots=snapshots, sizes=dict(state.size),
        file_keys=dict(state.key), first_seen=first_seen,
    )


class Rows:
    """Which row each package key's change belongs to, from the joining moves."""

    def __init__(self, edges: list[LineageEdge]) -> None:
        self._moves: dict[str, list[LineageEdge]] = defaultdict(list)
        for edge in sorted(edges, key=lambda e: e.index):
            if edge.joined:
                self._moves[edge.source].append(edge)

    def row(self, key: str, index: int) -> str:
        """The row for a change to ``key`` at commit ``index``.

        Follows each joining move made at or after ``index``: a package's
        history before its move belongs to the package it moved to. A later
        package that reuses the old name is not followed, since its changes
        come after the move.
        """
        while True:
            nxt = next((e for e in self._moves.get(key, ()) if index <= e.index), None)
            if nxt is None:
                return key
            key, index = nxt.target, nxt.index
