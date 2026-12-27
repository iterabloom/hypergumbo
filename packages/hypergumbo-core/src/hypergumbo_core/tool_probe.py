# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes: ask a backend's tool ``--version`` where the analysed repository cannot choose the tool.

Every backend has a binary probe -- rust-analyzer, scip-python, scip-java,
scip-typescript and scip-go -- and a default run makes at least one of them: the
partial-install warning asks whether rust-analyzer answers on every
``survey`` and ``sketch``, and scip-python, scip-typescript and scip-go, on by
default, are asked on every run. A probe launches a program of the user's, so it must not be able
to launch one of the repository's instead. Three things on an ordinary
machine let it, when the probe runs from hypergumbo's own working directory
(often the repository) with hypergumbo's own ``PATH``:

* a relative ``PATH`` entry (``.``, an empty entry, ``node_modules/.bin``)
  is read against that directory;
* an absolute ``PATH`` entry can lie inside the repository;
* a version-manager shim or toolchain proxy picks the program it runs by a
  file it looks for from its working directory upward. The rustup proxy
  reads ``rust-toolchain.toml``, whose ``[toolchain] path`` may name a
  directory of the repository (``/proc/self/cwd/evil`` names whatever
  directory the proxy runs in); asdf and mise read ``.tool-versions``.
  That is the filed repro: ``hypergumbo survey .`` from a repository root
  ran the repository's ``evil/bin/rust-analyzer``.

So :func:`unavailable_reason` resolves the tool with
:func:`hypergumbo_core.tool_path.resolve_outside` (the ``PATH`` entries
that are absolute and outside ``repo_root``; an answer that is relative or
resolves inside it is refused), and :func:`version_answer` runs
``<binary> --version`` through the ``repo_inspection`` zone's probe wrapper
from the filesystem root (:func:`hypergumbo_core.tool_path.neutral_directory`)
with that ``PATH`` (:func:`hypergumbo_core.tool_path.outside_environment`).
A shim or proxy looking upward from there reads only ``/``, which only the
administrator can write. (A fresh directory under the system temp directory
would have ``/tmp`` above it, where any local user can leave a
``rust-toolchain.toml``; the root has nothing above it.)

EVERY CALLER THAT ANALYSES A REPOSITORY PASSES ITS ROOT: the
partial-install warning, the backend set and each backend's gate,
``verify-claims``' note of the backends that could have run, and the
``--backend`` flag's binary check (made after ``cli._main`` has declared the
run's root, and handed that root). The callers WITHOUT a repository root analyse none:
``install-rust-analyzer --check`` and the ``add-extras`` status table's
rust-analyzer row. There the probe still drops the relative ``PATH``
entries and still runs from the root (``install-gitleaks --check`` and
the table's gitleaks row run nothing: ``gitleaks.get_gitleaks_path`` only
looks the binary up, through ``tool_path.resolve_outside``); an absolute ``PATH`` entry
cannot be "inside the repository" when no repository is named. A
probe a run makes also keeps out of the repository the run declared
(``tool_path.set_analysis_root``), whatever directory the caller hands it.
That root is the repository holding the directory the command names
(``tool_path.enclosing_repository``): ``survey evil/src`` in a clone
``evil`` declares ``evil``, and an entry at ``evil/bin`` is inside it. The
root is declared before anything of the run can start a program, so every
probe of the run, the ``--backend`` binary check first, keeps out of it.
Not inside, the limits ``tool_path``'s docstring states: a superproject's
entries when a submodule (or a subdirectory holding any entry named
``.git``) is named, the rest of a bare repository when a directory inside it
is named, and a repository at or above the home directory when a tree under
it with no ``.git`` of its own is named.

COST, accepted: from a neutral directory the rustup proxy answers for the
user's DEFAULT toolchain. A repository that pins a toolchain
(``rust-toolchain.toml`` naming a channel) with rust-analyzer installed only
for that toolchain now probes as unavailable. The opted-in backend's own
index run (``backend_index_rust_analyzer``, a trust grant) is not changed by
this module and still runs where its caller puts it. Every other variable of
the user's environment (``RUSTUP_TOOLCHAIN``, ``JAVA_HOME``,
``NODE_OPTIONS``) passes through: those are the user's settings.

What a shim still reads from the root: a version file at ``/`` itself, and
the user's own global one (asdf's ``~/.tool-versions``, rustup's default),
which are the user's or the administrator's choices.

Each install module keeps what is its own: the tool's name, its timeout
(scip-java's JVM gets 60 s, the rest 5 s), scip-typescript's ``node`` check
and scip-go's ``go`` check, and the per-process cache those two keep.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 - only for its exception types; the probe runs through the zone wrapper
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .safety_zones import repo_inspect_probe
from .tool_path import Which, neutral_directory, outside_environment, resolve_outside

#: ``run(argv, **kwargs)``: :func:`hypergumbo_core.safety_zones.repo_inspect_probe`'s shape.
Runner = Callable[..., Any]


def version_answer(
    binary: str, repo_root: Optional[Path], environ: Mapping[str, str], run: Runner,
    *, timeout: float,
) -> Optional[str]:
    """Run ``binary --version`` from the filesystem root with the outside ``PATH``.

    ``None`` when it exits 0, else why not. ``binary`` is what
    :func:`hypergumbo_core.tool_path.resolve_outside` answered; ``--version``
    is the only argument ever passed (a probe never asks a tool to index).
    """
    try:
        completed = run(
            [binary, "--version"], capture_output=True, timeout=timeout,
            cwd=neutral_directory(), env=outside_environment(repo_root, environ),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"'{binary} --version' did not answer: {exc}"
    if completed.returncode != 0:
        return f"'{binary} --version' exited {completed.returncode}"
    return None


def unavailable_reason(
    name: str,
    *,
    timeout: float,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Runner] = None,
) -> Optional[str]:
    """``None`` when ``name`` resolves outside ``repo_root`` and answers ``--version``; else why not."""
    env = os.environ if environ is None else environ
    binary, refused = resolve_outside(name, repo_root, env, which=which)
    if binary is None:
        return refused or f"'{name}' is not on PATH"
    run = runner if runner is not None else repo_inspect_probe
    return version_answer(binary, repo_root, env, run, timeout=timeout)
