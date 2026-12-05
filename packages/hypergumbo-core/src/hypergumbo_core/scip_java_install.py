# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-java backend.

scip-java (``org.scip-code:scip-java`` on Maven Central) is the SCIP producer
behind ``hypergumbo-lang-scip-java``, the type-checker backend for Java and
Kotlin. Unlike the two npm indexers it does not read source alone: it runs
the project's own Maven or Gradle build with a compiler plugin attached, so
indexing EXECUTES the analysed repository's build scripts and the plugins
its build declares. Its opt-in is therefore a trust grant (ADR-0045 ruling 5,
``hypergumbo trust-backend scip-java``), never a config preference, the same
tier the rust-analyzer backend has.

The binary on ``PATH`` is the launcher Coursier writes
(``coursier bootstrap org.scip-code:scip-java:<version> --main
org.scip_code.scip_java.ScipJava -o scip-java``): a small script that
starts a JVM on the scip-java jars, which it fetches into Coursier's cache
on first use. It needs a ``java`` on ``PATH`` (or ``JAVA_HOME``) to start.
The launcher must NOT be built with ``--standalone``: that packaging drops
a resource the Kotlin indexer loads, and every Kotlin module then fails
(``Unable to find extension point configuration
extensions/compiler-cli-root.xml``), measured on 0.14.2.

Two probes, the same two the other backends have:

* :func:`is_scip_java_available`: the launcher resolves on ``PATH`` and
  answers ``--version``, through the ``repo_inspection`` zone's probe
  wrapper. It reads nothing and builds nothing. (The 0.14.2 launcher prints
  ``0.0.0-SNAPSHOT`` as its version: the answer proves the JVM starts, not
  which release it is.)
* :func:`is_scip_java_integration_installed`: the Python wrapper package
  imports, so ``--backend scip-java`` cannot silently do nothing.

The pinned version is the one the recorded fixtures were produced with
(ADR-0057 §12).
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess  # nosec B404 — used only for its exception types; the probe runs through the safety-zone wrapper
from typing import Any, Callable, Optional

from .safety_zones import repo_inspect_probe

#: The producer launcher on ``PATH``.
SCIP_JAVA_BINARY = "scip-java"
#: Its Maven coordinates, without the version.
SCIP_JAVA_ARTIFACT = "org.scip-code:scip-java"
#: The JVM entry point the Coursier launcher must be told (the artifact's
#: manifest names none).
SCIP_JAVA_MAIN_CLASS = "org.scip_code.scip_java.ScipJava"
#: The version the recorded fixtures were produced with.
SCIP_JAVA_PINNED_VERSION = "0.14.2"
#: The Python integration package's import name.
SCIP_JAVA_INTEGRATION_MODULE = "hypergumbo_lang_scip_java"


def is_scip_java_available(
    *,
    which: Optional[Callable[[str], Optional[str]]] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bool:
    """True when the ``scip-java`` launcher resolves and answers ``--version``.

    The timeout is longer than the npm indexers' five seconds: the answer
    comes from a JVM, and a launcher run for the first time fetches its jars.
    """
    resolve = which if which is not None else shutil.which
    resolved = resolve(SCIP_JAVA_BINARY)
    if resolved is None:
        return False
    run = runner if runner is not None else repo_inspect_probe
    try:
        completed = run([resolved, "--version"], capture_output=True, timeout=60.0)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return bool(completed.returncode == 0)


def is_scip_java_integration_installed(
    *, find_spec: Optional[Callable[[str], Any]] = None,
) -> bool:
    """True when ``hypergumbo_lang_scip_java`` is importable (no import performed)."""
    lookup = find_spec if find_spec is not None else importlib.util.find_spec
    return lookup(SCIP_JAVA_INTEGRATION_MODULE) is not None
