# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shell-out wrapper for ``scip-typescript index``, and what it is asked to index.

``scip-typescript index --cwd <repo> --output FILE --no-progress-bar
<project>...`` runs the TypeScript compiler over each project and writes one
SCIP index. A project is a directory holding a ``tsconfig.json``, or the path
of a config file itself. The compiler reads source and config files and runs
none of the repository's code, which is why this backend is on by default
and its switch is a preference, not a trust grant.

WHAT IS NEVER PASSED. ``--yarn-workspaces`` and ``--pnpm-workspaces`` make
the indexer run ``yarn`` and ``pnpm`` inside the project, and a repository
can commit the yarn it wants run. ``--infer-tsconfig`` writes a
``tsconfig.json`` into a project directory that lacks one. hypergumbo finds
the projects itself and writes nothing into the repository.

WHICH PROJECTS (:func:`repository_projects`). Every ``tsconfig.json`` of the
repository that file discovery reaches is a project, and a ``jsconfig.json``
is one where its directory has no ``tsconfig.json``. Shallowest first: a
file that several projects include is written to the index once per project,
the translation keeps the first copy, and the root project's reading of a
file is the repository's own. A repository's projects carry what a single
made-up project cannot: path aliases, the JSX mode, module resolution.

WHAT NO PROJECT COVERS (:func:`write_rest_project`). Plain JavaScript in a
TypeScript project without ``allowJs``, a script beside the sources, a whole
repository with no config at all: the files of the syntax arm that no
project's index holds are indexed through a project of hypergumbo's own, a
``tsconfig.json`` in the scratch directory that names them by absolute path
with ``allowJs`` on. Paths in the index are relative to ``--cwd`` either way.

WHERE THE PROCESS RUNS. In the repository's root, and it writes nothing
there: the index goes to the scratch directory by absolute path.
scip-typescript 0.4.0 parses each ``tsconfig.json`` without telling the
compiler which file it is (``loadConfigFile`` calls
``ts.parseJsonConfigFileContent`` with no config file name), so the compiler
looks for type packages, ``node_modules/@types``, under the PROCESS
directory and not under the project. Started anywhere else, no ``@types``
package loads: ``fs.readFileSync`` and ``process.exit`` then have no
occurrence in the index at all, and a call of them is named by nobody. The
compiler reads there and runs nothing. A project deeper in the repository
with a ``node_modules/@types`` of its own, not hoisted to the root, still
loads none of it.

WHAT RUNS. The binary and the ``node`` its ``#!/usr/bin/env node`` line asks for are
found over the ``PATH`` entries that are absolute and outside the repository
(:mod:`hypergumbo_core.tool_path`); the child gets that ``PATH`` too. One
that resolves inside the repository is refused (:class:`ScipTypescriptRefused`)
and the backend is skipped with the reason; so is a binary that cannot be
launched at all. ``NODE_OPTIONS`` and ``NODE_PATH`` pass through, with a
heap limit added when the user set none (``node_memory``): they are the
user's settings, and a ``--require`` in ``NODE_OPTIONS`` runs what the user
put there.

PROJECTS MUST BE ABSOLUTE. scip-typescript 0.4.0 reads a relative project
against its process directory, not against ``--cwd``, and reports "missing
tsconfig.json" for each.

ONE BAD CONFIG ENDS A RUN. A ``tsconfig.json`` the compiler cannot parse
raises inside the indexer, and the index of every other project of that run
is lost with it (repositories that test tooling commit broken configs on
purpose). :func:`index_projects` therefore runs the projects together and,
when that run fails, one at a time, keeping the ones that succeed and
reporting the ones that do not. A run whose projects hold no file exits 1
with "no files got indexed"; that is an answer (:class:`ScipTypescriptNoFiles`),
not a crash.

:func:`run_scip_typescript_index` confirms the binary resolves, runs it with
stdout/stderr captured and a timeout, and returns the index bytes. The file
it reads is a sequence of serialized ``Index`` messages, which protobuf reads
as one merged message; two runs' bytes concatenated are again one index.
``which`` and ``runner`` are injectable so tests never touch ``PATH`` or
shell out.
"""
from __future__ import annotations

import json
import os
import subprocess  # nosec B404 — required for the scip-typescript invocation
from pathlib import Path
from typing import Any, Callable, Iterable, List, Mapping, Optional, Sequence, Tuple

from hypergumbo_core.discovery import find_files
from hypergumbo_core.node_memory import with_heap_limit
from hypergumbo_core.safety_zones import (
    backend_index_scip_typescript,
    tmp_artifact_mkdir,
    tmp_artifact_write,
)
from hypergumbo_core.scip_typescript_install import SCIP_TYPESCRIPT_BINARY
from hypergumbo_core.tool_output import with_output_tail
from hypergumbo_core.tool_path import Which, outside_environment, resolve_outside

#: V8's fatal-error text when the heap limit is reached. The limit is set from
#: the machine's memory (:mod:`hypergumbo_core.node_memory`) unless the user set
#: one; when it is still too small the failure names the knob.
_NODE_HEAP_EXHAUSTED = b"JavaScript heap out of memory"

#: What the indexer prints, at exit 1, when its projects held no file. It
#: prints the same line after an exception ended the run, so the line counts
#: only when node printed no stack trace.
_NO_FILES = b"no files got indexed"
_STACK_FRAME = b"\n    at "

#: Compiler options of the project hypergumbo writes for the files no
#: project of the repository covers. ``allowJs`` is the point; ``checkJs``
#: stays off because nobody asked for diagnostics; ``jsx`` must be set for a
#: ``.jsx`` or ``.tsx`` file to parse as one.
REST_COMPILER_OPTIONS = {
    "allowJs": True,
    "checkJs": False,
    "noEmit": True,
    "skipLibCheck": True,
    "jsx": "preserve",
}


class ScipTypescriptError(Exception):
    """Base class for :func:`run_scip_typescript_index` failures."""


class ScipTypescriptNotInstalled(ScipTypescriptError):
    """The ``scip-typescript`` binary is not resolvable."""


class ScipTypescriptRefused(ScipTypescriptNotInstalled):
    """The binary, or the ``node`` it needs, resolves inside the analysed repository."""


class ScipTypescriptInvocationFailed(ScipTypescriptError):
    """The binary ran but exited non-zero or timed out; carries stderr and the exit code."""

    def __init__(self, message: str, stderr: bytes, *, returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode


class ScipTypescriptNoFiles(ScipTypescriptError):
    """The projects of the run held no file to index (the indexer's exit 1)."""


class ScipTypescriptNoOutput(ScipTypescriptError):
    """The invocation exited 0 but wrote no index."""

    def __init__(self, message: str, stderr: bytes) -> None:
        super().__init__(message)
        self.stderr = stderr


def repository_projects(repo_root: Path) -> List[Path]:
    """The repository's own projects, as absolute paths, shallowest first.

    A directory holding a ``tsconfig.json`` is given as the directory; a
    ``jsconfig.json`` whose directory has no ``tsconfig.json`` is given as
    the file, which is how the indexer is told to read a config of another
    name. Discovery is the syntax arm's (``find_files``), so a config under
    ``node_modules`` or an ignored directory is not a project.
    """
    root = repo_root.resolve()
    ts_dirs = {path.resolve().parent for path in find_files(repo_root, ["tsconfig.json"])}
    projects = set(ts_dirs)
    for path in find_files(repo_root, ["jsconfig.json"]):
        resolved = path.resolve()
        if resolved.parent not in ts_dirs:
            projects.add(resolved)

    def depth_then_name(project: Path) -> Tuple[int, str]:
        return (len(project.relative_to(root).parts), str(project))

    return sorted(projects, key=depth_then_name)


def write_rest_project(directory: Path, files: Iterable[Path]) -> Path:
    """Write hypergumbo's own project for ``files`` into ``directory``; return it.

    ``directory`` is in the caller's scratch space. The project names each
    file by absolute path, so the compiler reads them where they are and
    nothing is written into the repository.
    """
    tmp_artifact_mkdir(directory, parents=True, exist_ok=True)
    config = {
        "compilerOptions": REST_COMPILER_OPTIONS,
        "files": sorted(str(path.resolve()) for path in files),
    }
    tmp_artifact_write(directory / "tsconfig.json", json.dumps(config, indent=1))
    return directory


def run_scip_typescript_index(
    repo_root: Path,
    projects: Sequence[Path],
    *,
    cwd: Path,
    output_name: str = "index.scip",
    scip_typescript_bin: str = SCIP_TYPESCRIPT_BINARY,
    timeout_sec: float = 900.0,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> bytes:
    """Run ``scip-typescript index`` over ``projects`` and return the SCIP bytes.

    ``cwd`` is a caller-owned scratch directory that receives the index;
    the repository is never written to. The process itself is started in
    the repository's root (module docstring, WHERE THE PROCESS RUNS). The
    timeout defaults to 15 minutes.
    The binary and ``node`` are found outside the repository (module
    docstring, WHAT RUNS).
    """
    env = os.environ if environ is None else environ
    resolved, refused = resolve_outside(scip_typescript_bin, repo_root, env, which=which)
    if refused is not None:
        raise ScipTypescriptRefused(refused)
    if resolved is None:
        # The install steps live in the analyzer's warning, not here: this
        # message becomes the pass's skip_reason in the emitted map.
        raise ScipTypescriptNotInstalled(f"'{scip_typescript_bin}' is not on PATH")
    _node, node_refused = resolve_outside("node", repo_root, env, which=which)
    if node_refused is not None:
        raise ScipTypescriptRefused(node_refused)
    output = cwd / output_name
    argv = [
        resolved, "index", "--cwd", str(repo_root.resolve()),
        "--output", str(output), "--no-progress-bar",
        *[str(project) for project in projects],
    ]
    # The default launcher is the declared ``analyser_backend`` zone wrapper,
    # so the self-proof sees the launch; ``runner`` stays the test seam.
    run = runner if runner is not None else backend_index_scip_typescript
    try:
        completed = run(  # nosec B603 — argv is built here from a resolved binary
            argv, cwd=str(repo_root.resolve()), capture_output=True,
            timeout=timeout_sec, check=False,
            env=with_heap_limit(outside_environment(repo_root, env)),
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        raise ScipTypescriptInvocationFailed(
            f"scip-typescript index timed out after {timeout_sec:.0f}s on {repo_root}", stderr,
        ) from exc
    except OSError as exc:
        # Gone since the probe, not executable, a bad interpreter line: the
        # backend is skipped with this reason, not a traceback.
        raise ScipTypescriptNotInstalled(f"could not launch '{resolved}': {exc}") from exc
    stderr = completed.stderr or b""
    if completed.returncode != 0:
        if _NO_FILES in (completed.stdout or b"") and _STACK_FRAME not in stderr:
            raise ScipTypescriptNoFiles(f"scip-typescript found no file to index in {repo_root}")
        hint = (
            "; node ran out of heap -- raise it with NODE_OPTIONS=--max-old-space-size=<MB>"
            if _NODE_HEAP_EXHAUSTED in stderr else ""
        )
        raise ScipTypescriptInvocationFailed(
            f"scip-typescript index exited {completed.returncode} on {repo_root}{hint}",
            stderr, returncode=completed.returncode,
        )
    if not output.is_file():
        raise ScipTypescriptNoOutput(
            f"scip-typescript index exited 0 but wrote no {output}", stderr,
        )
    return output.read_bytes()


def index_projects(
    repo_root: Path,
    projects: Sequence[Path],
    *,
    cwd: Path,
    log: Callable[[str], None],
    invoke: Optional[Callable[..., bytes]] = None,
) -> bytes:
    """The index of ``projects``: one run, or one run each when that fails.

    Returns the concatenated bytes of the runs that produced an index (empty
    when none did). A project that fails alone is reported through ``log``
    and left out; a missing binary is not caught here, since no other run
    would find it either.
    """
    do_invoke = invoke if invoke is not None else run_scip_typescript_index
    if not projects:
        return b""
    try:
        return do_invoke(repo_root, projects, cwd=cwd)
    except ScipTypescriptNoFiles:
        return b""
    except (ScipTypescriptInvocationFailed, ScipTypescriptNoOutput) as exc:
        if len(projects) == 1:
            log(f"scip-typescript could not index {projects[0]}: {with_output_tail(str(exc), exc.stderr)}")
            return b""
        log(f"scip-typescript failed on the projects together "
            f"({with_output_tail(str(exc), exc.stderr)}); indexing them one at a time")
    parts: List[bytes] = []
    for number, project in enumerate(projects):
        try:
            parts.append(do_invoke(repo_root, [project], cwd=cwd, output_name=f"index-{number}.scip"))
        except ScipTypescriptNoFiles:
            continue
        except (ScipTypescriptInvocationFailed, ScipTypescriptNoOutput) as exc:
            log(f"scip-typescript could not index {project}: {with_output_tail(str(exc), exc.stderr)}")
    return b"".join(parts)
