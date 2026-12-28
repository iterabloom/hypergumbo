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
  symlinks resolved, not inside the repository, in their order, then
  ``install-backend``'s own ``bin`` (:func:`backend_tools_root`), so a
  program the user installed wins;
* :func:`resolve_outside`: ``which`` over that ``PATH`` only, the answer
  resolved through its symlinks, and refused (``None`` with a reason) when it
  is still inside the repository, a link from outside pointing in;
* :func:`outside_environment`: the process environment with that ``PATH``,
  for the child, so a ``#!/usr/bin/env node`` line in the tool resolves its
  interpreter by the same rule.

WHICH REPOSITORY. Each function takes the directory its caller asks about,
and a run also declares the repository it analyses
(:func:`set_analysis_root`, by ``cli._main`` for every command that names
one): an entry inside EITHER is not used. A caller asking git about
``R/web`` (discovery's committed-directory check) would otherwise test
``PATH`` against ``R/web`` and keep an entry at ``R/bin``, so the
repository would supply git after all. The declaration lives here, in the
one place every launch's ``PATH`` is filtered, rather than in an argument
threaded through every discovery helper: a helper that forgets it cannot
narrow the test. It is process state, read from every thread of the run
(a context variable would not reach the analyzer pool's threads), set and
restored by the caller (``previous = set_analysis_root(root)`` ...
``restore_analysis_root(previous)``), so two ``main()`` calls in one process,
or one inside another, each see their own root; the test suite restores it
after every test.

THE DECLARED ROOT is the repository that holds the directory the command
names (:func:`enclosing_repository`): the nearest of that directory and its
ancestors that holds an entry NAMED ``.git``, whatever it is (a directory, a
file, a link, a dangling link, an empty file or directory: the test is
``os.path.lexists``, not "is a repository"). A command
naming ``R/sub`` in a clone ``R`` declares ``R``, so an entry at ``R/bin``
is inside. With no ``.git`` entry at or above it, the named directory
itself. The home directory and every directory above it are never taken
from below: when the nearest ``.git`` holder is the home directory or one of
its ancestors, the root is the named directory, so a user whose home
directory is a repository (a dotfiles checkout) keeps ``~/.cargo/bin`` and
``~/.local/bin`` while analysing a tree under home with no ``.git`` of its
own; a command naming the home directory declares the home directory. The
file system is read and nothing is started: ``git`` is not asked where the
work tree's top is, because starting a program to decide which programs may
start is the wrong order. The named directory is resolved through its
symlinks first, and the ancestors tested are those of the resolved path;
the home directory is ``Path.home()`` resolved, and with none resolvable no
directory is excepted. The rule is applied by :func:`set_analysis_root`
itself, not by its caller, so a second place that declares a root cannot
declare the bare directory by forgetting it. ``cli._main`` declares the root
before anything of the run can start a program (the ``--backend`` binary
check included). Restoring is :func:`restore_analysis_root`, which puts
back exactly the value :func:`set_analysis_root` returned and applies no
rule: the file system can change during a run (a ``.git`` removed, a
directory deleted, a parent replaced by a link), and the rule re-applied
then would give another directory.

LIMITS of the rule. The NEAREST holder wins: a submodule or a linked work
tree has a ``.git`` file of its own, so analysing a submodule (or a
directory inside one) declares the submodule, and the superproject's
``bin/`` is outside it; any entry named ``.git`` in a subdirectory (one an
unpacked archive or a build left there; ``git clone`` cannot carry one)
narrows the root to that subdirectory the same way. A bare repository has
no ``.git`` entry, so naming a directory inside one (``x.git/refs``)
declares that directory alone. A repository at or above the home
directory is never the root of a tree below it: a ``PATH`` entry elsewhere
in that repository is outside when a subdirectory with no ``.git`` is
analysed, and with ``HOME`` pointing inside the analysed checkout (some CI
setups do) the whole checkout is "at or above home".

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
scip-python, scip-java, scip-typescript, scip-go), ``git`` and gitleaks resolve their
program here. For an index run the working directory, and what the indexer
does once started, stay the backend's: rust-analyzer and scip-java build
the project under a trust grant, scip-go runs ``go list`` with the module as
working directory, and scip-python runs pip and python with the project as
working directory, so which python it gets is settled first, from a neutral
directory (its ``invoke.settle_python``).
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable, Mapping, Optional, Tuple

#: ``which(name, path=...)``: :func:`shutil.which`'s shape.
Which = Callable[..., Optional[str]]


#: The repository the running command analyses (:func:`set_analysis_root`).
_ANALYSIS_ROOT: Optional[Path] = None


def _home() -> Optional[Path]:
    """The user's home directory with its symlinks resolved, or None when unknown."""
    try:
        return Path.home().resolve()
    except (RuntimeError, KeyError):
        return None


def enclosing_repository(named: Path) -> Path:
    """The repository holding ``named``: the directory a run declares as its root.

    ``named`` resolved, then the nearest of it and its ancestors holding a
    ``.git`` entry (``os.path.lexists``: a directory, a file, or a link); the
    resolved ``named`` when none does, or when the nearest is the home
    directory or one of its ancestors. The module docstring, "THE DECLARED
    ROOT", says why each clause.
    """
    resolved = named.resolve()
    home = _home()
    for candidate in (resolved, *resolved.parents):
        if os.path.lexists(candidate / ".git"):
            if home is not None and (candidate == home or candidate in home.parents):
                return resolved
            return candidate
    return resolved


def set_analysis_root(root: Optional[Path]) -> Optional[Path]:
    """Declare the repository this run analyses; return the one declared before.

    ``root`` is the directory the command names; the repository declared is
    :func:`enclosing_repository` of it. Every ``PATH`` filtered here, for
    every launch of the run, then leaves out the entries inside that
    repository as well as those inside the directory the caller asks about.
    The caller hands what this returns to :func:`restore_analysis_root` when
    its run ends, on every exit path. Raises what ``Path.resolve`` raises
    for a name that cannot be resolved (a symlink loop).
    """
    global _ANALYSIS_ROOT
    previous = _ANALYSIS_ROOT
    _ANALYSIS_ROOT = None if root is None else enclosing_repository(root)
    return previous


def restore_analysis_root(previous: Optional[Path]) -> None:
    """Put back exactly the root :func:`set_analysis_root` returned.

    No rule is applied: the value was declared under the file system as it
    was then, and re-deriving it now could give another directory.
    """
    global _ANALYSIS_ROOT
    _ANALYSIS_ROOT = previous


def analysis_root() -> Optional[Path]:
    """The repository the running command declared (resolved), or None."""
    return _ANALYSIS_ROOT


def _roots(repo_root: Optional[Path]) -> list[Path]:
    """The directories a launch must keep out of: the one asked about and the run's."""
    roots = [] if repo_root is None else [repo_root.resolve()]
    declared = analysis_root()
    if declared is not None:
        roots.append(declared)
    return roots


def _inside(path: Path, roots: "list[Path]") -> bool:
    return any(path == root or root in path.parents for root in roots)


def backend_tools_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    """Where ``hypergumbo install-backend`` keeps the programs it installs.

    ``$XDG_DATA_HOME/hypergumbo/backends``, ``~/.local/share`` by default. One
    directory below it per program, and ``bin`` for what starts them. The user's
    own ``PATH`` and shell files never name it: :func:`outside_path` does.
    """
    data = (os.environ if environ is None else environ).get("XDG_DATA_HOME")
    base = Path(data) if data and os.path.isabs(data) else Path.home() / ".local" / "share"
    return base / "hypergumbo" / "backends"


def outside_path(repo_root: Optional[Path], environ: Mapping[str, str]) -> str:
    """``PATH`` with every entry that is relative, or inside ``repo_root`` or the
    run's declared root, removed, and hypergumbo's own backend programs last:
    one the user installed wins."""
    roots = _roots(repo_root)
    kept = []
    own = backend_tools_root(environ) / "bin"
    entries = environ.get("PATH", "").split(os.pathsep)
    for entry in [*entries, str(own)] if own.is_dir() else entries:
        if not entry or not os.path.isabs(entry):
            continue
        if _inside(Path(entry).resolve(), roots):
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

    A launch of this interpreter as ``python -m <module>`` or ``python -c
    <code>`` starts here too (the install commands' pip and their two
    checks): both forms put the working directory first on ``sys.path``,
    and an inherited one is wherever the user typed the command, very often
    the repository about to be analysed, whose ``pip.py`` would then run in
    pip's place. The directory is given rather than the interpreter's
    ``-P``, which Python 3.10 does not have. A path such a launch names is
    made absolute first.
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
    when it is not absolute, or when it lies inside ``repo_root`` or the
    run's declared root with its symlinks resolved. ``(None, None)``: not
    on that ``PATH`` at all.
    """
    look = which if which is not None else shutil.which
    found = look(name, path=outside_path(repo_root, environ))
    if found is None:
        return None, None
    if not os.path.isabs(found):
        return None, f"'{name}' resolved to the relative path {found!r}"
    real = Path(found).resolve()
    if _inside(real, _roots(repo_root)):
        return None, f"'{name}' resolves inside the analysed repository ({real})"
    return found, None


def found_only_inside(
    name: str,
    repo_root: Optional[Path],
    environ: Mapping[str, str],
    *,
    which: Optional[Which] = None,
) -> Optional[str]:
    """Why ``name`` is not run, when the only copy found is the repository's.

    A sentence for the user, or ``None`` when ``name`` resolves outside the
    repository or is on no ``PATH`` entry at all. Two ways to get one: the
    first hit on the outside ``PATH`` resolves inside the repository or is
    relative (:func:`resolve_outside`'s refusal), or the name is found only
    through an entry :func:`outside_path` leaves out. A message that said
    "not installed" there, with install steps, sent the user to install a
    program they have; this says where it was and why it was not run. The
    path is the repository's text, so control characters are made visible.
    Only looked up, never run.
    """
    from .terminal_text import visible

    binary, refused = resolve_outside(name, repo_root, environ, which=which)
    if binary is not None:
        return None
    if refused is None:
        look = which if which is not None else shutil.which
        found = look(name, path=environ.get("PATH", ""))
        if found is None:
            return None
        refused = (f"'{name}' is found only through a PATH entry that is "
                   f"relative or inside the analysed repository ({found})")
    return (f"{visible(refused)}, so it is not run: hypergumbo does not run a "
            "program the analysed repository supplies")
