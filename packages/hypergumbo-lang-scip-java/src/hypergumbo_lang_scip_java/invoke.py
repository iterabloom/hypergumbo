# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shell-out wrapper for ``scip-java index``: which build, which goals, which environment.

``scip-java index --output FILE --targetroot DIR -- <build arguments>``, run
in the repository, runs the project's own Maven or Gradle build with a
compiler plugin attached (a ``javac`` wrapper for Maven, an init script for
Gradle) and writes one SCIP index from what the compilers recorded. THE
BUILD EXECUTES THE REPOSITORY'S CODE: its build scripts, the plugins its
build declares, and the build tool its wrapper names. That is why this
backend's opt-in is a trust grant (:mod:`hypergumbo_core.backend_selection`).

WHICH BUILD (:func:`build_tool_of`). A ``pom.xml`` at the repository root is
a Maven build; a ``build.gradle(.kts)`` or ``settings.gradle(.kts)`` there is
a Gradle build. With both, Maven is chosen and the choice is logged. With
neither there is nothing to run, and :class:`ScipJavaNoBuild` says so. The
tool is passed as ``--build-tool`` so scip-java never guesses differently.

WHICH GOALS. scip-java's own default for Maven is ``clean verify
-DskipTests``. ``verify`` runs every plugin bound up to that phase, and a
build that binds its test plugins to a property of its own ignores
``-DskipTests`` (jedis ran its 2,467 unit tests that way in the feasibility
run). The goals here stop at compilation: ``clean test-compile``, so no test
phase is reached whatever the build's properties say (:data:`MAVEN_ARGUMENTS`).
For Gradle, scip-java's default is kept (``clean scipPrintDependencies
scipCompileAll``, the last a task its init script adds that depends on every
compile task, tests' included), with ``--continue`` so that one module that
fails does not stop the others (:data:`GRADLE_ARGUMENTS`). Both begin with
``clean``: the build's own output directories in the repository are deleted
and rebuilt, because a compiler that skips an up-to-date file records
nothing for it.

A BUILD THAT FAILS IN PART. With ``--continue`` a Gradle build that fails in
one module exits non-zero after compiling the rest, and scip-java then writes
no index, though the modules that compiled leave per-file ``.scip`` shards in
the targetroot. ``scip-java aggregate`` (which runs no build) joins those
shards and that index is returned; an index scip-java does write on a
non-zero exit is returned as it is. Either way the failure is reported
through ``log`` as a partial index, never as a complete one. A failed run
that leaves no shard, or whose aggregation writes nothing, raises, and so
does a run that exits 0 without an index.

THE NETWORK GOES THROUGH THE USER'S PROXY (:func:`build_environment`). The
build tool downloads what the build declares. A JVM does not read the
``https_proxy`` / ``http_proxy`` variables curl and Python read, so when they
are set and ``JAVA_TOOL_OPTIONS`` names no proxy already, the proxy is added
to ``JAVA_TOOL_OPTIONS`` as the JVM's own system properties
(``-Dhttps.proxyHost`` ..., ``-Dhttp.nonProxyHosts`` from ``no_proxy``),
which every JVM of the build reads, the Gradle daemon included. Maven's
resolver reads neither: for a Maven build a settings file naming the same
proxy is written in the scratch directory and passed as the GLOBAL settings
(``-gs``), so the user's own ``~/.m2/settings.xml`` still applies over it.
A proxy that re-signs HTTPS (a TLS-inspecting egress) needs its certificate
in a truststore the JVM is told about; that is the user's
``JAVA_TOOL_OPTIONS`` (``-Djavax.net.ssl.trustStore=...``), passed through
unchanged. hypergumbo builds no truststore.

WHERE IT WRITES. The index and scip-java's semanticdb directory go to the
caller's scratch directory (``--output``, ``--targetroot``). The build writes
where it always writes (``target/``, ``build/``, ``.gradle/``, ``.kotlin/``
in the repository; ``~/.m2``, ``~/.gradle``). scip-java's temporary javac
wrapper and init script go to the system temp directory and are removed.

WHICH LAUNCHER. ``scip-java`` is found over the ``PATH`` entries outside the
repository (``hypergumbo_core.tool_path.resolve_outside``: no relative
entry, no entry inside the repository), an answer that resolves inside it
is refused (:class:`ScipJavaRefused`, with the reason), and the build gets
that same ``PATH`` (``outside_environment``), so the ``java``, ``mvn`` or
``gradle`` it starts from ``PATH`` is not found in the repository either. A
wrapper the build itself names (``./gradlew``, ``./mvnw``) is the
repository's and runs under the trust grant.

``which`` and ``runner`` are injectable so tests never touch ``PATH`` or
shell out.
"""
from __future__ import annotations

import subprocess  # nosec B404 — required for the scip-java invocation
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

from hypergumbo_core.safety_zones import backend_index_scip_java, tmp_artifact_write
from hypergumbo_core.scip_java_install import SCIP_JAVA_BINARY
from hypergumbo_core.tool_path import Which, outside_environment, resolve_outside

MAVEN = "maven"
GRADLE = "gradle"

_MAVEN_FILES = ("pom.xml",)
_GRADLE_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")

#: The Maven build arguments: compile main and test sources, run nothing else
#: of the test phase. ``-DskipTests`` is kept for plugins bound before
#: ``test-compile`` that honour it; it is not what keeps the tests from running.
MAVEN_ARGUMENTS = ("--batch-mode", "-DskipTests", "clean", "test-compile")

#: scip-java's own Gradle goals, plus ``--continue``.
GRADLE_ARGUMENTS = ("clean", "scipPrintDependencies", "scipCompileAll", "--continue")

#: How many lines of the build's output a failure message carries.
_TAIL_LINES = 25


class ScipJavaError(Exception):
    """Base class for :func:`run_scip_java_index` failures."""


class ScipJavaNotInstalled(ScipJavaError):
    """The ``scip-java`` launcher is not resolvable."""


class ScipJavaRefused(ScipJavaNotInstalled):
    """The launcher resolves inside the analysed repository; the message says where."""


class ScipJavaNoBuild(ScipJavaError):
    """The repository root holds no Maven or Gradle build."""


class ScipJavaInvocationFailed(ScipJavaError):
    """The build ran and wrote no index: it exited non-zero or timed out."""

    def __init__(self, message: str, output: bytes, *, returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.output = output
        self.returncode = returncode


class ScipJavaNoOutput(ScipJavaError):
    """The invocation exited 0 but wrote no index."""

    def __init__(self, message: str, output: bytes) -> None:
        super().__init__(message)
        self.output = output


def build_tool_of(repo_root: Path, *, log: Optional[Callable[[str], None]] = None) -> str:
    """``"maven"`` or ``"gradle"``: the build at the repository root."""
    maven = any((repo_root / name).is_file() for name in _MAVEN_FILES)
    gradle = any((repo_root / name).is_file() for name in _GRADLE_FILES)
    if maven and gradle and log is not None:
        log(f"scip-java: {repo_root} holds a Maven and a Gradle build; indexing through Maven")
    if maven:
        return MAVEN
    if gradle:
        return GRADLE
    raise ScipJavaNoBuild(f"no pom.xml, build.gradle(.kts) or settings.gradle(.kts) at {repo_root}")


def _first(environ: Mapping[str, str], *names: str) -> Optional[str]:
    for name in names:
        value = environ.get(name)
        if value:
            return value
    return None


def proxy_endpoints(environ: Mapping[str, str]) -> Dict[str, "tuple[str, int]"]:
    """``{"https": (host, port), "http": (host, port)}`` from the proxy variables set."""
    endpoints: Dict[str, "tuple[str, int]"] = {}
    for scheme in ("https", "http"):
        url = _first(environ, f"{scheme}_proxy", f"{scheme.upper()}_PROXY")
        if not url:
            continue
        parts = urlsplit(url if "://" in url else f"http://{url}")
        if parts.hostname:
            endpoints[scheme] = (parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    return endpoints


def _non_proxy_hosts(environ: Mapping[str, str]) -> List[str]:
    """``no_proxy`` entries the JVM's pattern syntax can say (a CIDR range cannot)."""
    raw = _first(environ, "no_proxy", "NO_PROXY") or ""
    hosts = []
    for entry in (e.strip() for e in raw.split(",")):
        if not entry or "/" in entry:
            continue
        hosts.append(f"*{entry}" if entry.startswith(".") else entry)
    return hosts


def build_environment(environ: Mapping[str, str]) -> Dict[str, str]:
    """The build's environment: ``environ``, with the proxy in ``JAVA_TOOL_OPTIONS``."""
    env = dict(environ)
    existing = env.get("JAVA_TOOL_OPTIONS", "")
    endpoints = proxy_endpoints(environ)
    if not endpoints or "proxyHost" in existing:
        return env
    options = [
        f"-D{scheme}.{key}={value}"
        for scheme, (host, port) in endpoints.items()
        for key, value in (("proxyHost", host), ("proxyPort", port))
    ]
    hosts = _non_proxy_hosts(environ)
    if hosts:
        options.append(f"-Dhttp.nonProxyHosts={'|'.join(hosts)}")
    env["JAVA_TOOL_OPTIONS"] = " ".join(filter(None, [existing, *options]))
    return env


def maven_proxy_settings(environ: Mapping[str, str]) -> Optional[str]:
    """A Maven settings document naming the proxy, or ``None`` when none is set."""
    endpoints = proxy_endpoints(environ)
    if not endpoints:
        return None
    hosts = "|".join(_non_proxy_hosts(environ))
    proxies = "".join(
        f"<proxy><id>hypergumbo-{scheme}</id><active>true</active><protocol>{scheme}</protocol>"
        f"<host>{escape(host, quote=False)}</host><port>{port}</port>"
        + (f"<nonProxyHosts>{escape(hosts, quote=False)}</nonProxyHosts>" if hosts else "")
        + "</proxy>"
        for scheme, (host, port) in endpoints.items()
    )
    return f"<settings><proxies>{proxies}</proxies></settings>\n"


def build_arguments(tool: str, scratch: Path, environ: Mapping[str, str]) -> List[str]:
    """The arguments after ``--``: the goals, and Maven's proxy settings when one is set."""
    if tool == GRADLE:
        return list(GRADLE_ARGUMENTS)
    arguments = list(MAVEN_ARGUMENTS)
    settings = maven_proxy_settings(environ)
    if settings is not None:
        path = scratch / "maven-proxy-settings.xml"
        tmp_artifact_write(path, settings)
        arguments[1:1] = ["-gs", str(path)]
    return arguments


def _tail(output: bytes) -> str:
    lines = output.decode("utf-8", "replace").splitlines()
    return "\n".join(lines[-_TAIL_LINES:])


def run_scip_java_index(
    repo_root: Path,
    *,
    scratch: Path,
    log: Callable[[str], None],
    environ: Optional[Mapping[str, str]] = None,
    scip_java_bin: str = SCIP_JAVA_BINARY,
    timeout_sec: float = 1800.0,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bytes:
    """Run ``scip-java index`` in ``repo_root`` and return the SCIP bytes.

    ``scratch`` is a caller-owned directory that receives the index and the
    semanticdb files. The timeout defaults to 30 minutes: a cold build
    downloads its dependencies first.

    scip-java writes no index when the build exits non-zero, even when most
    modules compiled (okhttp: one Gradle task fails, 672 per-file shards are
    left). Then, when the targetroot holds any ``.scip`` shard, ``scip-java
    aggregate`` (which runs no build) joins them into the index, and the run
    says so; when it writes nothing, the build's failure is raised.
    """
    import os

    env_in = os.environ if environ is None else environ
    resolved, refused = resolve_outside(scip_java_bin, repo_root, env_in, which=which)
    if refused is not None:
        raise ScipJavaRefused(refused)
    if resolved is None:
        # The install steps live in the analyzer's warning, not here: this
        # message becomes the pass's skip_reason in the emitted map.
        raise ScipJavaNotInstalled(f"'{scip_java_bin}' is not on PATH")
    child_env = build_environment(outside_environment(repo_root, env_in))
    tool = build_tool_of(repo_root, log=log)
    output = scratch / "index.scip"
    targetroot = scratch / "targetroot"
    argv = [
        resolved, "index", "--build-tool", tool,
        "--output", str(output), "--targetroot", str(targetroot),
        "--", *build_arguments(tool, scratch, env_in),
    ]
    # The default launcher is the declared ``analyser_backend`` zone wrapper,
    # so the self-proof sees the launch; ``runner`` stays the test seam.
    run = runner if runner is not None else backend_index_scip_java
    try:
        completed = run(  # nosec B603 — argv is built here from a resolved binary
            argv, cwd=str(repo_root), env=child_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout_sec, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        captured = exc.output if isinstance(exc.output, bytes) else b""
        raise ScipJavaInvocationFailed(
            f"scip-java index timed out after {timeout_sec:.0f}s on {repo_root}", captured,
        ) from exc
    captured = completed.stdout or b""
    if not output.is_file() and completed.returncode != 0:
        shards = sum(1 for _ in targetroot.rglob("*.scip")) if targetroot.is_dir() else 0
        if shards:
            log(
                f"scip-java index ({tool}) exited {completed.returncode} on {repo_root} and wrote "
                f"no index; aggregating the {shards} SCIP shards the modules that compiled left. "
                f"The build's last lines:\n{_tail(captured)}",
            )
            try:
                run(  # nosec B603 — argv is built here from a resolved binary
                    [resolved, "aggregate", "--output", str(output), "--targetroot", str(targetroot)],
                    cwd=str(scratch), env=child_env, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, timeout=timeout_sec, check=False,
                )
            except subprocess.TimeoutExpired:
                pass
            if output.is_file():
                return output.read_bytes()
    if not output.is_file():
        if completed.returncode != 0:
            raise ScipJavaInvocationFailed(
                f"scip-java index ({tool}) exited {completed.returncode} on {repo_root} and wrote "
                f"no index; the build's last lines:\n{_tail(captured)}",
                captured, returncode=completed.returncode,
            )
        raise ScipJavaNoOutput(f"scip-java index exited 0 but wrote no {output}", captured)
    if completed.returncode != 0:
        log(
            f"scip-java index ({tool}) exited {completed.returncode} on {repo_root} but wrote an "
            f"index: the build failed in part, and the index covers what compiled. The build's "
            f"last lines:\n{_tail(captured)}",
        )
    return output.read_bytes()
