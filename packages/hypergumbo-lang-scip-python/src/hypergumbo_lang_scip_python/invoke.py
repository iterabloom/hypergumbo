# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shell-out wrapper for ``scip-python index`` (WI-nanom).

``scip-python index --cwd <project> --project-name NAME --project-version 0
--output FILE`` writes a SCIP index for a Python project; pyright resolves the project's own
modules and whatever is importable from the invoking interpreter's
environment (so a project analysed inside its own virtualenv gets its
dependencies typed too). It runs none of the project's code — static
inference only — which is why this backend's switch is a preference and
not a trust grant. It does launch pip and python from ``PATH`` to list the
installed packages; ``hypergumbo_core.safety_zones.backend_index_scip_python``
says which, and from where.

The project goes in ``--cwd``. scip-python 0.6.6 takes no positional
project: handed one, it ignores it, indexes its own working directory and
exits 0 -- and since the subprocess runs in a scratch directory, it indexes
that empty directory ("Total Project Files 0") and returns a valid, empty
index (history: WI-nijod). The version is a constant: left out, it is
the project's git revision, and outside a git checkout the indexer crashes
on the first module (``normalizeNameOrVersion``). Nothing downstream reads
it -- translation keys on the descriptors -- and a constant keeps symbol
strings identical from one commit to the next.

:func:`run_scip_python_index` confirms the binary resolves OUTSIDE the
project (``hypergumbo_core.tool_path.resolve_outside``: no relative
``PATH`` entry, no entry inside the project, and an answer that resolves
inside it is refused with :class:`ScipPythonRefused`), runs it with the
environment whose ``PATH`` has those entries removed (so the ``node``,
``pip`` and ``python`` it starts are not found inside the project either,
save in the virtual environment the user activated, below), and with
stdout/stderr captured and a timeout, and returns the index bytes. Failure
modes map to three exceptions the analyzer turns into pass-silence codes:
not installed (``dependency_unavailable``), non-zero exit or timeout
(``pass_crashed``), and exit-0-with-no-index (``unreported``). ``which`` and
``runner`` are injectable so tests never touch ``PATH`` or shell out.

THE VIRTUAL ENVIRONMENT THE USER ACTIVATED IS KEPT (:func:`index_environment`).
scip-python reads the project's installed packages by running pip and
python, and pyright types a call into a dependency only when that
dependency is installed where that python looks. An in-project ``.venv`` is
the ordinary Python layout, and dropping its ``bin`` with every other entry
inside the project left the index run with the system python, which has none
of the project's packages: on hypergumbo's own tree the share of method calls
typed fell from 98.6% to 54.5%. So the child's ``PATH`` is the outside
``PATH`` with, in front, the ``bin`` directory of the active virtual
environment, when ``VIRTUAL_ENV`` is set in the caller's environment, names
an existing directory, and that ``bin`` directory is itself on the caller's
``PATH`` -- the marks of an environment the user's own shell activated. A
``.venv`` the repository merely ships is not kept, and no other entry inside
the repository comes back. Why this is the user's decision and not the
repository's: the backend is ``starts_programs_in_project``, so only the
user, never the repository, can switch it, and activating a repository's virtual environment is already
the decision to run its programs (every program the index run starts by
name -- pip, python, and the ``node`` of scip-python's own ``#!/usr/bin/env
node`` line -- may then come from that directory). The ``scip-python``
program itself is still found outside the repository. A virtual environment
outside the repository was never dropped. A conda environment
(``CONDA_PREFIX``) inside the repository is not kept by this rule: only
``VIRTUAL_ENV`` is read.

THE REPOSITORY DOES NOT CHOOSE THE PYTHON (:func:`settle_python`). scip-python
changes into the project before it starts pip and python, and a version
manager's shim (asdf, mise, pyenv) looks there for a version file: the
repository would name the program. So the question is settled before
scip-python starts: the first python on the child's ``PATH`` is asked, from a
neutral directory, which interpreter it is, and starters for exactly that one
go in front of the ``PATH`` under the four names scip-python looks for. A shim
then answers with the user's own default version. A python that does not answer
is replaced by a starter that fails, never left for a shim to find.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess  # nosec B404 — required for the scip-python invocation
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from hypergumbo_core.node_memory import with_heap_limit
from hypergumbo_core.safety_zones import (
    backend_index_scip_python,
    repo_inspect_probe,
    tmp_artifact_mkdir,
    tmp_artifact_write,
)
from hypergumbo_core.scip_python_install import SCIP_PYTHON_BINARY
from hypergumbo_core.tool_path import Which, neutral_directory, outside_environment, resolve_outside


#: V8's fatal-error text when the heap limit is reached. The limit is set from
#: the machine's memory (:mod:`hypergumbo_core.node_memory`) unless the user set
#: one, so this is met when the machine or the user's own limit is too small for
#: the project; the failure names the knob.
_NODE_HEAP_EXHAUSTED = b"JavaScript heap out of memory"


class ScipPythonError(Exception):
    """Base class for :func:`run_scip_python_index` failures."""


class ScipPythonNotInstalled(ScipPythonError):
    """The ``scip-python`` binary is not resolvable."""


class ScipPythonRefused(ScipPythonNotInstalled):
    """The binary resolves inside the analysed project; the message says where."""


class ScipPythonInvocationFailed(ScipPythonError):
    """The binary ran but exited non-zero or timed out; carries stderr and the exit code."""

    def __init__(self, message: str, stderr: bytes, *, returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode


class ScipPythonNoOutput(ScipPythonError):
    """The invocation exited 0 but wrote no index."""

    def __init__(self, message: str, stderr: bytes) -> None:
        super().__init__(message)
        self.stderr = stderr


def index_environment(project: Path, environ: Mapping[str, str]) -> Dict[str, str]:
    """The index run's environment: the ``PATH`` outside ``project``, with the
    ``bin`` of the virtual environment the user activated in front when it was
    left out (the module docstring says when, and why)."""
    child = outside_environment(project, environ)
    venv = environ.get("VIRTUAL_ENV", "")
    if not (os.path.isabs(venv) and os.path.isdir(venv)):
        return child
    activated = os.path.realpath(os.path.join(venv, "bin"))
    kept = child["PATH"].split(os.pathsep) if child["PATH"] else []
    for entry in environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(entry) and os.path.realpath(entry) == activated:
            if entry not in kept:
                child["PATH"] = os.pathsep.join([entry, *kept])
            break
    return child


#: Which interpreter a ``python3`` is, and whether it has pip.
_WHICH_PYTHON = "import importlib.util as u, sys; print(sys.executable); print(u.find_spec('pip') is not None)"

#: ``python -m pip`` with the working directory off the import path: the
#: project may hold a ``pip.py``.
_RUN_PIP = ("import sys; sys.path[:] = [p for p in sys.path if p]; from runpy import run_module; "
            "run_module('pip', run_name='__main__', alter_sys=True)")


def settle_python(child: Mapping[str, str], scratch: Path) -> Dict[str, str]:
    """``child`` with starters for one settled python and its pip in front of its ``PATH``.

    The module docstring says why. An interpreter without pip gets a ``pip``
    that lists no packages: scip-python stops when it finds none at all.
    """
    found = shutil.which("python3", path=child["PATH"]) or shutil.which("python", path=child["PATH"])
    answer: "list[str]" = []
    if found is not None:
        try:
            asked = repo_inspect_probe(
                [found, "-c", _WHICH_PYTHON], cwd=str(neutral_directory()), env=dict(child),
                capture_output=True, text=True, timeout=60.0, check=False)
            answer = asked.stdout.splitlines() if asked.returncode == 0 else []
        except (OSError, subprocess.SubprocessError):
            answer = []
    python = pip = "exit 127"
    if len(answer) == 2 and os.path.isabs(answer[0]):
        python = f'exec {shlex.quote(answer[0])} "$@"'
        pip = f'exec {shlex.quote(answer[0])} -c {shlex.quote(_RUN_PIP)} "$@"'
    if python == "exit 127" or answer[1] != "True":
        pip = "echo '[]'"
    programs = scratch / "programs"
    tmp_artifact_mkdir(programs, exist_ok=True)
    for name, line in (("python3", python), ("python", python), ("pip3", pip), ("pip", pip)):
        tmp_artifact_write(programs / name, f"#!/bin/sh\n{line}\n", executable=True)
    return {**child, "PATH": os.pathsep.join([str(programs), child["PATH"]])}


def run_scip_python_index(
    project: Path,
    *,
    cwd: Path,
    project_name: str = "hypergumbo-target",
    scip_python_bin: str = SCIP_PYTHON_BINARY,
    timeout_sec: float = 1500.0,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> bytes:
    """Run ``scip-python index`` on ``project`` and return the SCIP bytes.

    ``cwd`` is a caller-owned scratch directory that receives ``index.scip``;
    the project itself is never written to. The timeout defaults to 25
    minutes: a tree of 2,600 Python files (this repository) takes about 22
    on a six-core machine with a 9 GB heap, and a larger monorepo still
    fails visibly rather than hanging the pipeline.
    """
    env = os.environ if environ is None else environ
    resolved, refused = resolve_outside(scip_python_bin, project, env, which=which)
    if refused is not None:
        raise ScipPythonRefused(refused)
    if resolved is None:
        # The install steps live in the analyzer's warning, not here: this
        # message becomes the pass's skip_reason in the emitted map.
        raise ScipPythonNotInstalled(f"'{scip_python_bin}' is not on PATH")
    output = cwd / "index.scip"
    argv = [
        resolved, "index", "--cwd", str(project),
        "--project-name", project_name,
        "--project-version", "0",
        "--output", str(output),
    ]
    # INV-tusos: the default launcher is the declared ``analyser_backend``
    # zone wrapper, so the self-proof sees the launch; ``runner`` stays the
    # test seam.
    run = runner if runner is not None else backend_index_scip_python
    # Settled before the launch: a failure to settle the interpreter is not a
    # failure to launch scip-python, and must not be reported as one.
    child_env = with_heap_limit(settle_python(index_environment(project, env), cwd))
    try:
        completed = run(  # nosec B603 — argv is built here from a resolved binary
            argv, cwd=str(cwd), capture_output=True, timeout=timeout_sec, check=False,
            env=child_env,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        raise ScipPythonInvocationFailed(
            f"scip-python index timed out after {timeout_sec:.0f}s on {project}", stderr,
        ) from exc
    except OSError as exc:
        # Gone since the probe, not executable, a bad interpreter line: the
        # backend is skipped with this reason, not recorded as a crash.
        raise ScipPythonNotInstalled(f"could not launch '{resolved}': {exc}") from exc
    if completed.returncode != 0:
        stderr = completed.stderr or b""
        hint = (
            "; node ran out of heap -- raise it with NODE_OPTIONS=--max-old-space-size=<MB>"
            if _NODE_HEAP_EXHAUSTED in stderr else ""
        )
        raise ScipPythonInvocationFailed(
            f"scip-python index exited {completed.returncode} on {project}{hint}",
            stderr, returncode=completed.returncode,
        )
    if not output.is_file():
        raise ScipPythonNoOutput(
            f"scip-python index exited 0 but wrote no {output}", completed.stderr or b"",
        )
    return output.read_bytes()
