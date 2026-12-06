# SPDX-License-Identifier: AGPL-3.0-or-later
"""Find an external tool on ``PATH`` without finding one the analysed repository supplies.

A backend that analyses a repository launches programs of the user's own
(``scip-typescript``, the ``node`` its ``#!/usr/bin/env node`` line asks for)
from a process whose working directory may be inside that repository. Three
things on an ordinary machine then let the repository choose the program:

* a ``PATH`` entry that is not absolute (``.``, an empty entry, which POSIX
  reads as ``.``, or ``node_modules/.bin``) is read against the working
  directory, so with the working directory in the repository, ``which`` and
  the kernel's own lookup find ``./scip-typescript`` or the repository's
  ``node_modules/.bin/node``;
* an absolute ``PATH`` entry can itself lie inside the repository (a shell
  that put ``$PWD/node_modules/.bin`` first);
* a version-manager shim (asdf, a ``.tool-versions`` or ``.nvmrc`` reader)
  picks the program by looking up from its working directory.

So a launch resolves the tool with :func:`resolve_outside` and runs it with
:func:`outside_environment` from a working directory outside the repository:

* :func:`outside_path`: the ``PATH`` entries that are absolute and, with
  symlinks resolved, not inside the repository, in their order;
* :func:`resolve_outside`: ``which`` over that ``PATH`` only, the answer
  resolved through its symlinks, and refused (``None`` with a reason) when it
  is still inside the repository, a link from outside pointing in;
* :func:`outside_environment`: the process environment with that ``PATH``,
  for the child, so a ``#!/usr/bin/env node`` line in the tool resolves its
  interpreter by the same rule.

The working directory is the caller's to choose: the scratch directory a
launch already writes into, or :func:`neutral_directory` (the filesystem
root) for a launch that writes nothing (git, an availability probe). A shim
reading a version file finds none of the repository's there.

WHAT THIS DOES NOT CLOSE. Every other variable of the user's environment
passes through, ``NODE_OPTIONS`` and ``NODE_PATH`` among them: they are the
user's settings, not the repository's, and a ``--require`` in ``NODE_OPTIONS``
runs what the user put there. A ``PATH`` entry outside the repository is
trusted as the user's, whatever it holds.

One rule for every launch of a user-installed program on behalf of an
analysis: every backend's availability probe and index run (rust-analyzer,
scip-python, scip-java, scip-typescript), ``git`` and gitleaks resolve their
program here. For an index run the working directory, and what the indexer
does once started, stay the backend's: rust-analyzer and scip-java build
the project under a trust grant, and scip-python runs pip and python with
the project as working directory, where a shim reads the project's version
file.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable, Mapping, Optional, Tuple

#: ``which(name, path=...)``: :func:`shutil.which`'s shape.
Which = Callable[..., Optional[str]]


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def outside_path(repo_root: Optional[Path], environ: Mapping[str, str]) -> str:
    """``PATH`` with every entry that is relative, or inside ``repo_root``, removed."""
    root = repo_root.resolve() if repo_root is not None else None
    kept = []
    for entry in environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        if root is not None and _inside(Path(entry).resolve(), root):
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def neutral_directory() -> str:
    """The filesystem root: a working directory in no repository.

    A launch that needs no scratch space of its own starts here. A shim
    looking for a version file from its working directory upward then reads
    only ``/`` itself, which only the administrator can write, where a
    directory under the system temp directory would also have ``/tmp``
    above it, which every local user can.
    """
    return os.path.abspath(os.sep)


def outside_environment(repo_root: Optional[Path], environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` with its ``PATH`` replaced by :func:`outside_path`."""
    child = dict(environ)
    child["PATH"] = outside_path(repo_root, environ)
    return child


def resolve_outside(
    name: str,
    repo_root: Optional[Path],
    environ: Mapping[str, str],
    *,
    which: Optional[Which] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """``(the path which answered, None)`` for ``name``, or ``(None, why not)``.

    ``which`` is asked over :func:`outside_path` only. Its answer is refused
    when it is not absolute, or when it lies inside ``repo_root`` with its
    symlinks resolved. ``(None, None)``: not on that ``PATH`` at all.
    """
    look = which if which is not None else shutil.which
    found = look(name, path=outside_path(repo_root, environ))
    if found is None:
        return None, None
    if not os.path.isabs(found):
        return None, f"'{name}' resolved to the relative path {found!r}"
    real = Path(found).resolve()
    if repo_root is not None and _inside(real, repo_root.resolve()):
        return None, f"'{name}' resolves inside the analysed repository ({real})"
    return found, None
