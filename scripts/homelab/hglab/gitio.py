# SPDX-License-Identifier: AGPL-3.0-or-later
"""Running git, and the few readings of a repository the modules share.

Everything a pusher names reaches these functions: refs, paths, file content. So

* git's output is decoded without ever failing (bytes that are not UTF-8 become
  surrogate escapes), because one name the decoder refused would stop every later
  reading of the same list;
* lists of names are asked for NUL-separated (``-z``) or one to a line and split on
  that one character alone. Without ``-z`` git puts quotes round a name with a
  non-ASCII character in it, and such a name then matches no pattern;
* changed files are listed WITHOUT rename detection. With it a renamed file is listed
  under its new name only, and the old name, which may be a governed path, a pipeline
  file or a source file, is not in the list at all.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

ZERO = "0" * 40


class GitError(RuntimeError):
    """git exited non-zero where the caller needed an answer."""


def run(repo: Path, *args: str, stdin: str | None = None,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
        ["git", "-C", str(repo), *args], input=stdin, env=env,  # noqa: S607
        capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
        check=False)


def git(repo: Path, *args: str, stdin: str | None = None) -> str:
    """git's standard output, stripped; :class:`GitError` when it fails."""
    done = run(repo, *args, stdin=stdin)
    if done.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {done.stderr.strip() or done.returncode}")
    return done.stdout.strip()


def ok(repo: Path, *args: str) -> bool:
    return run(repo, *args).returncode == 0


def resolve(repo: Path, ref: str) -> str:
    """The object a ref names, or ``""`` when there is none."""
    done = run(repo, "rev-parse", "--verify", "--quiet", ref)
    return done.stdout.strip() if done.returncode == 0 else ""


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return ok(repo, "merge-base", "--is-ancestor", older, newer)


def _entries(repo: Path, base: str, tip: str) -> list[tuple[str, str]]:
    """``(what changed, path)`` for each file ``tip`` changes against its merge-base
    with ``base``: the raw record (modes and blobs before and after) and the path."""
    fork = git(repo, "merge-base", base, tip)
    done = run(repo, "diff-tree", "-r", "--no-renames", "-z", "--no-commit-id", fork, tip)
    if done.returncode != 0:
        raise GitError(f"git diff-tree {fork} {tip}: {done.stderr.strip()}")
    fields = done.stdout.split("\0")
    return [(fields[i], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


def changed_files(repo: Path, base: str, tip: str) -> list[str]:
    """The files ``tip`` changes against its merge-base with ``base``; for a rename,
    both the name it had and the name it has."""
    return sorted(path for _record, path in _entries(repo, base, tip))


def change_identity(repo: Path, base: str, tip: str) -> str:
    """A name for the change ``tip`` makes against its merge-base with ``base``.

    A hash over every changed path with its mode and blob BEFORE and AFTER. Two tips
    have the same identity exactly when they change the same files from the same
    content to the same content. A rebase over commits that touch other files keeps
    it. Anything else does not: a different line, different whitespace, the same edit
    made at another place in the file, a changed mode, or the same files rebased over a
    change to one of them. ``""`` when the change is empty.

    ``git patch-id`` is not used: it ignores whitespace and line positions, so it gives
    one name to changes that are not the same change.
    """
    entries = sorted((path, record) for record, path in _entries(repo, base, tip))
    if not entries:
        return ""
    text = "".join(f"{record}\0{path}\0" for path, record in entries)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def store_blob(repo: Path, text: str) -> str:
    return git(repo, "hash-object", "-w", "--stdin", stdin=text)


def refs_under(repo: Path, prefix: str) -> dict[str, str]:
    """``{ref name: object}`` for every ref under ``prefix``."""
    out = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    found = {}
    for line in out.split("\n"):
        name, _, sha = line.rpartition(" ")
        if name:
            found[name] = sha
    return found
