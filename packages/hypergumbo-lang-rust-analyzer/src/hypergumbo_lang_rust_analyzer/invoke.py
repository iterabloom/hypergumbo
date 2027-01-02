# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shell-out wrapper for ``rust-analyzer scip`` (WI-duzul Slice B-first).

How It Works
------------
Calling ``rust-analyzer scip /path/to/workspace`` emits ``index.scip``
in the current working directory. This module wraps that invocation in
a single function, :func:`run_rust_analyzer_scip`, that:

1. Confirms ``rust-analyzer`` is resolvable on ``PATH`` (or at the
   explicit binary path the caller passes in), looking only outside the
   workspace: ``hypergumbo_core.tool_path.resolve_outside`` skips every
   relative ``PATH`` entry and every entry inside the workspace, and
   refuses an answer that resolves inside it
   (:class:`~.backend_runner.IndexerRefused`, with the reason).
2. Invokes ``rust-analyzer scip <workspace>`` with stdout/stderr
   captured, a configurable timeout, a scratch cwd, and the environment
   with that same ``PATH`` (``outside_environment``), so the ``cargo`` it
   starts is not found inside the workspace either. What cargo then runs
   (the workspace's ``build.rs`` and proc macros) is the trust grant's.
3. Returns the emitted SCIP index as ``bytes`` suitable for feeding
   straight into :func:`translate_scip_to_hg`.

Failure modes are mapped to three dedicated exceptions so callers can
discriminate between "binary not installed" (WI-nohah territory — fall
through to ``rust.py``), "invocation failed or timed out" (genuine
error — surface to the user), and "binary ran but produced no .scip
file" (likely a cargo metadata error — surface with the captured
stderr).

Why This Design
---------------
* WI-zakub established that rust-analyzer SCIP indexing is 10x slower
  than tree-sitter at every realistic size. The ``timeout`` argument
  defaults to 600 seconds so an unexpectedly large workspace fails
  visibly rather than hanging the analyzer pipeline.
* A dedicated ``rust_analyzer_bin`` kwarg (default ``"rust-analyzer"``)
  keeps the function testable without shell PATH mutations: tests
  pass an absolute path to a fake script. Production callers use the
  default to pick up the user's install.
* The scratch ``cwd`` is supplied by the caller (typically a
  ``tempfile.mkdtemp()``); this module does not own temporary
  directories so callers can manage cleanup and reuse for caching if
  they choose.

Whether this launch happens at all, and what a failure of it becomes, is
decided in :mod:`hypergumbo_core.backend_runner`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from hypergumbo_core.backend_runner import find_program, start_indexer, written_index
from hypergumbo_core.safety_zones import backend_index_rust_analyzer
from hypergumbo_core.tool_path import Which, outside_environment


def run_rust_analyzer_scip(
    workspace: Path,
    *,
    cwd: Path,
    rust_analyzer_bin: str = "rust-analyzer",
    timeout_sec: float = 600.0,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> bytes:
    """Run ``rust-analyzer scip`` on *workspace* and return the SCIP bytes.

    ``cwd`` is the directory in which the subprocess runs; this is where
    ``index.scip`` is written and subsequently read. Callers are
    expected to pass a fresh empty directory (``tempfile.mkdtemp()`` is
    the usual pattern) so the read is unambiguous.

    ``rust_analyzer_bin`` is looked up over the ``PATH`` entries outside
    the workspace (module docstring, step 1). The lookup is injectable via
    the ``which`` kwarg (``which(name, path=...)``, as ``shutil.which``) so
    tests can simulate a missing binary without mutating the process
    environment; ``environ`` defaults to ``os.environ``.

    ``runner`` is an injectable ``subprocess.run`` stand-in (signature
    ``runner(cmd, *, cwd, capture_output, timeout) -> CompletedProcess``)
    so tests can exercise the success / non-zero-exit / timeout /
    no-output paths without actually spawning rust-analyzer.

    Raises the errors of :mod:`hypergumbo_core.backend_runner`, per the module
    docstring.
    """
    env = os.environ if environ is None else environ
    resolved = find_program(rust_analyzer_bin, workspace, env, which=which)
    completed = start_indexer(
        runner if runner is not None else backend_index_rust_analyzer, [resolved, "scip", str(workspace)],
        what="rust-analyzer scip", where=workspace, timeout_sec=timeout_sec,
        cwd=str(cwd), capture_output=True, env=outside_environment(workspace, env),
    )
    return written_index(completed, cwd / "index.scip", what="rust-analyzer scip", where=workspace)
