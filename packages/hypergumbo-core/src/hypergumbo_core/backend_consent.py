# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ask before a backend runs the analysed repository's code (ADR-0045 ruling 9).

Every type-checker backend is used when it is installed. Two of them cannot
read a repository without running it: rust-analyzer runs the crate's
``build.rs`` and proc macros, scip-java runs the Maven or Gradle build. For
those, installed is not the same as asked for, so this module stands between:
before a command analyses anything, :func:`settle_code_running_backends` makes
sure each one that WOULD run has been answered for, and asks when it has not.

WHAT IS AN ANSWER, highest first: ``--backend`` on the command line and the
backend's environment variable (the CLI writes the first into the second, so
both are read here as the variable); a decision recorded for this repository
(``hypergumbo trust-backend``, or ``always`` / ``never`` typed here). With any
of them nothing is asked.

NO ANSWER IS NEVER TAKEN FOR ONE. At a terminal the question waits. Where
nobody could answer (no terminal on stdin, or the question could not be seen
because stderr is redirected, or stdin closes) the command stops with
:class:`BackendConsentNeeded`, which says how to answer in advance and names
the safe answer first. It does not carry on without the backend: the map would
differ from the one a person at a terminal gets, and only a line on stderr
would say so.

A GRANT THAT LAPSED IS ASKED ABOUT AGAIN. A changed build file revokes a grant
(:func:`~hypergumbo_core.backend_trust.read_decision`), and to the gates a
revoked grant reads as a refusal. Here it is told apart from one: the person
said yes to other code than what is there now.

ONLY WHAT WOULD RUN IS ASKED ABOUT: both halves of the backend are installed,
the repository holds what it would run, where the backend would find it, and no
``--scip-index`` takes the place of running it. The cheap questions come first;
the probe that starts the program comes last.

The answer travels to the backend's gate in the environment variable, as the
flag does (:mod:`hypergumbo_core.backend_selection` says when that is sound:
here, because the variable was silent or the question would not have been put).
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, MutableMapping, Optional

from .backend_presence import is_backend_installed
from .backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    SCIP_JAVA_ENV_VAR,
    resolve_rust_analyzer_optin,
    resolve_scip_java_optin,
)
from .backend_trust import read_decision, record_decision
from .discovery import find_files
from .rust_analyzer_install import finds_a_cargo_project
from .supplied_index import supplied_backends

#: The build files scip-java looks for at the repository root, per tool.
_JVM_BUILDS = (
    ("Maven", ("pom.xml",)),
    ("Gradle", ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")),
)


class BackendConsentNeeded(Exception):
    """A backend would run the repository's code, and nobody is there to ask."""


@dataclass(frozen=True)
class _Pending:
    """One backend that would run the repository's code, unanswered."""

    backend: str
    flag: str
    variable: str
    has: str
    reads: str
    runs: str
    lapsed: bool


def _holds(repo_root: Path, patterns: "list[str]") -> bool:
    return next(iter(find_files(repo_root, patterns)), None) is not None


def _rust_work(repo_root: Path) -> Optional[str]:
    """What rust-analyzer would run here, or None."""
    return "Rust code" if finds_a_cargo_project(repo_root) else None


def _java_work(repo_root: Path) -> Optional[str]:
    """What scip-java would run here: the root's build, when there is Java or Kotlin to read."""
    for tool, names in _JVM_BUILDS:
        if any((repo_root / name).is_file() for name in names):
            return f"a {tool} build" if _holds(repo_root, ["*.java", "*.kt"]) else None
    return None


def _installed(backend: str, repo_root: Path) -> bool:
    """Whether both halves of ``backend`` are here: the Python package and the program."""
    return is_backend_installed(backend.replace("_", "-"), repo_root=repo_root)


_BACKENDS = (
    ("rust_analyzer", "rust-analyzer", RUST_ANALYZER_ENV_VAR, resolve_rust_analyzer_optin, _rust_work,
     "the Rust here", "its code as you:\nits build scripts (build.rs) and its proc macros."),
    ("scip_java", "scip-java", SCIP_JAVA_ENV_VAR, resolve_scip_java_optin, _java_work,
     "the Java and Kotlin here", "that build as you:\nits scripts, its plugins, and whatever they download."),
)


def _pending(
    repo_root: Path, environ: MutableMapping[str, str], installed: Callable[[str, Path], bool],
) -> "list[_Pending]":
    """The backends that would run this repository's code and have not been answered for."""
    found = []
    supplied = supplied_backends(repo_root, environ)
    for backend, flag, variable, resolve, work, reads, runs in _BACKENDS:
        if backend in supplied:  # it reads an index, and runs nothing of the project
            continue
        recorded = None if variable in environ else read_decision(repo_root, backend, environ=environ)
        lapsed = recorded is not None and recorded.recorded_grant and recorded.build_changed
        if not lapsed and resolve(environ=environ, repo_root=repo_root) is not None:
            continue
        has = work(repo_root)
        if has is not None and installed(backend, repo_root):
            found.append(_Pending(backend, flag, variable, has, reads, runs, lapsed))
    return found


def _no_terminal_message(pending: "list[_Pending]") -> str:
    """Why the run stopped, and how to answer in advance, the safe answer first."""
    what = " ".join(f"This repository has {p.has}, and {p.flag} is installed." for p in pending)
    lines = [
        what,
        "Using it would run this repository's code as you, and there is no terminal to ask.",
        "",
        "Say which you want:",
        f"  {'--backend tree-sitter':<26}don't run it",
    ]
    lines += [f"  {'--backend ' + p.flag:<26}run it (only if you trust this repository)" for p in pending]
    if len(pending) > 1:
        lines += ["", "--backend can be given more than once."]
    return "\n".join(lines)


def _ask(pending: _Pending, read: Callable[[], str], write: Callable[[str], object]) -> str:
    """Put the question until it is answered: ``y``, ``a``, ``n`` or ``never``."""
    write(
        f"\nThis repository has {pending.has}, and {pending.flag} is installed.\n"
        + ("You said always, but its build files have changed since.\n" if pending.lapsed else "")
        + f"\nTo analyse {pending.reads} precisely, hypergumbo would run {pending.runs}\n\n"
        "Run it?\n"
        "  [y] this time\n"
        "  [a] always for this repository\n"
        "  [N] no, analyse without it\n"
        "  [never] no, and don't ask again for this repository\n"
    )
    known = {"y": "y", "yes": "y", "a": "a", "always": "a", "n": "n", "no": "n", "": "n", "never": "never"}
    while True:
        write("> ")
        line = read()
        if not line:  # stdin closed: not an answer
            raise BackendConsentNeeded(_no_terminal_message([pending]))
        answer = known.get(line.strip().lower())
        if answer is not None:
            return answer
        write("Type y, a, n or never.\n")


def _at_a_terminal() -> bool:
    """Whether a person can both see the question (stderr) and answer it (stdin)."""
    return sys.stdin.isatty() and sys.stderr.isatty()


def settle_code_running_backends(
    repo_root: Path,
    *,
    environ: Optional[MutableMapping[str, str]] = None,
    interactive: Optional[bool] = None,
    read: Optional[Callable[[], str]] = None,
    write: Optional[Callable[[str], object]] = None,
    installed: Optional[Callable[[str, Path], bool]] = None,
) -> None:
    """Make sure every backend that would run ``repo_root``'s code has an answer.

    Writes the answer into ``environ`` (the process's by default), where the
    backend's gate and the results-cache key read it. Raises
    :class:`BackendConsentNeeded` when a question is due and nobody can answer.
    """
    env = os.environ if environ is None else environ
    if not repo_root.is_dir():
        return
    pending = _pending(repo_root, env, _installed if installed is None else installed)
    if not pending:
        return
    if not (_at_a_terminal() if interactive is None else interactive):
        raise BackendConsentNeeded(_no_terminal_message(pending))
    for one in pending:
        answer = _ask(one, read or sys.stdin.readline, write or sys.stderr.write)
        if answer in ("a", "never"):
            record_decision(repo_root, one.backend, answer == "a", environ=env)
        env[one.variable] = "1" if answer in ("y", "a") else "0"
