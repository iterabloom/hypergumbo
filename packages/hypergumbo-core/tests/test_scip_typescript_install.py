# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-typescript backend .

Mirrors ``rust_analyzer_install``: the binary probe is ``which`` plus a
``--version`` smoke test through the ``repo_inspection`` zone wrapper, and
the integration probe is an ``importlib`` lookup. Both take injectable
callables so no test touches ``PATH`` or shells out.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pytest

from hypergumbo_core.scip_typescript_install import (
    SCIP_TYPESCRIPT_BINARY,
    SCIP_TYPESCRIPT_NPM_PACKAGE,
    SCIP_TYPESCRIPT_PINNED_VERSION,
    is_scip_typescript_available,
    is_scip_typescript_integration_installed,
    scip_typescript_unavailable_reason,
)


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _found(name: str, **_: Any) -> Optional[str]:
    return f"/fake/bin/{name}"


class TestTheBinaryProbe:
    def test_the_constants_name_the_pinned_npm_package(self) -> None:
        assert SCIP_TYPESCRIPT_BINARY == "scip-typescript"
        assert SCIP_TYPESCRIPT_NPM_PACKAGE == "@sourcegraph/scip-typescript"
        assert SCIP_TYPESCRIPT_PINNED_VERSION == "0.4.0"

    def test_missing_binary_is_unavailable_without_running_anything(self) -> None:
        calls: list[list[str]] = []
        assert is_scip_typescript_available(which=lambda n, **_: None, runner=lambda argv, **kw: calls.append(argv)) is False
        assert calls == []

    def test_a_working_binary_is_available(self) -> None:
        seen: list[list[str]] = []

        def runner(argv, **kwargs):
            seen.append(argv)
            return _Completed(returncode=0, stdout=b"0.4.0\n")

        assert is_scip_typescript_available(which=_found, runner=runner) is True
        assert seen == [["/fake/bin/scip-typescript", "--version"]]

    def test_a_broken_binary_is_unavailable(self) -> None:
        assert is_scip_typescript_available(which=_found, runner=lambda argv, **kw: _Completed(returncode=1)) is False

    def test_a_timeout_or_oserror_is_unavailable(self) -> None:
        def timeout(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 5.0)

        def oserror(argv, **kw):
            raise OSError("boom")

        assert is_scip_typescript_available(which=_found, runner=timeout) is False
        assert is_scip_typescript_available(which=_found, runner=oserror) is False


class TestTheProbeRunsNothingOfTheRepository:
    """The probe's binary and ``node`` are found outside the analysed
    repository, and it runs from a scratch directory with that ``PATH``."""

    def test_the_probe_runs_outside_the_repository_with_an_outside_path(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "repo"
        (repo / "node_modules" / ".bin").mkdir(parents=True)
        asked_paths: list[str] = []
        seen: dict[str, Any] = {}

        def which(name: str, path: str = "") -> Optional[str]:
            asked_paths.append(path)
            return f"/usr/bin/{name}"

        def runner(argv: list[str], **kwargs: Any) -> _Completed:
            seen.update(kwargs, argv=argv)
            return _Completed()

        # XDG_DATA_HOME: where hypergumbo's own backend programs would be. Named
        # here, and empty, so the PATH below does not depend on what this machine
        # has installed.
        environ = {"PATH": os.pathsep.join(
            [".", "", "node_modules/.bin", str(repo / "node_modules" / ".bin"), "/usr/bin"]),
                   "XDG_DATA_HOME": str(tmp_path / "data")}
        assert is_scip_typescript_available(
            repo_root=repo, environ=environ, which=which, runner=runner) is True
        assert asked_paths == ["/usr/bin", "/usr/bin"]  # scip-typescript, then node
        assert seen["argv"] == ["/usr/bin/scip-typescript", "--version"]
        assert seen["env"]["PATH"] == "/usr/bin"
        assert seen["cwd"] == os.path.abspath(os.sep)  # the filesystem root

    @pytest.mark.parametrize("tool", ["scip-typescript", "node"])
    def test_a_tool_that_resolves_inside_the_repository_is_refused(
        self, tmp_path: Path, tool: str,
    ) -> None:
        """An absolute ``PATH`` entry outside the repository holding a link
        into it: the resolved program is the repository's."""
        repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        bin_dir.mkdir()
        (repo / tool).write_text("#!/bin/sh\n")
        (bin_dir / tool).symlink_to(repo / tool)
        ran: list[list[str]] = []

        def which(name: str, path: str = "") -> Optional[str]:
            return str(bin_dir / name) if name == tool else f"/usr/bin/{name}"

        reason = scip_typescript_unavailable_reason(
            repo_root=repo, environ={"PATH": str(bin_dir)}, which=which,
            runner=lambda argv, **kw: ran.append(argv))
        assert reason is not None and "inside the analysed repository" in reason
        assert ran == []

    def test_a_relative_answer_from_which_is_refused(self) -> None:
        reason = scip_typescript_unavailable_reason(
            environ={"PATH": "/usr/bin"}, which=lambda name, **_: f"bin/{name}",
            runner=lambda argv, **kw: _Completed())
        assert reason is not None and "relative path" in reason

    def test_the_reasons(self) -> None:
        """Control: the reason is None exactly when the probe says available."""
        assert scip_typescript_unavailable_reason(
            environ={"PATH": "/usr/bin"}, which=lambda n, **_: None) == (
            "'scip-typescript' is not on PATH")
        assert scip_typescript_unavailable_reason(
            environ={"PATH": "/usr/bin"}, which=_found,
            runner=lambda argv, **kw: _Completed(returncode=3)) == (
            "'/fake/bin/scip-typescript --version' exited 3")
        assert scip_typescript_unavailable_reason(
            environ={"PATH": "/usr/bin"}, which=_found,
            runner=lambda argv, **kw: _Completed()) is None


class TestTheIntegrationProbe:
    def test_present_and_absent(self) -> None:
        assert is_scip_typescript_integration_installed(find_spec=lambda name: object()) is True
        assert is_scip_typescript_integration_installed(find_spec=lambda name: None) is False

    def test_the_default_asks_importlib_for_the_package(self) -> None:
        asked: list[str] = []

        def find_spec(name: str):
            asked.append(name)
            return None

        is_scip_typescript_integration_installed(find_spec=find_spec)
        assert asked == ["hypergumbo_lang_scip_typescript"]


class TestOneProbePerProcess:
    """The default runner's answer is kept per (binary, node, PATH): a run
    asks twice (the resolved backend set, then the gate) and probes once."""

    def _tools(self, tmp_path: Path, answer: int) -> "tuple[Path, Path]":
        tools, count = tmp_path / "tools", tmp_path / "count"
        tools.mkdir()
        binary = tools / SCIP_TYPESCRIPT_BINARY
        binary.write_text(f'#!/bin/sh\necho x >> "{count}"\nexit {answer}\n')
        binary.chmod(0o755)
        return tools, count

    def test_the_same_binary_and_path_are_probed_once(self, tmp_path: Path) -> None:
        tools, count = self._tools(tmp_path, 0)
        environ = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin"])}
        for _ in range(3):
            assert scip_typescript_unavailable_reason(repo_root=tmp_path / "repo", environ=environ) is None
        assert count.read_text().count("x") == 1
        # Another PATH is another key, the binary and node the same: probed again.
        other = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin", str(tmp_path / "x")])}
        assert scip_typescript_unavailable_reason(environ=other) is None
        assert count.read_text().count("x") == 2

    def test_a_failed_answer_is_kept_too(self, tmp_path: Path) -> None:
        tools, count = self._tools(tmp_path, 4)
        environ = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin"])}
        first = scip_typescript_unavailable_reason(environ=environ)
        assert first is not None and first.endswith("exited 4")
        assert scip_typescript_unavailable_reason(environ=environ) == first
        assert count.read_text().count("x") == 1

    def test_an_injected_runner_is_never_kept(self) -> None:
        ran: list[Any] = []

        def runner(argv: Any, **_kw: Any) -> _Completed:
            ran.append(argv)
            return _Completed()

        for _ in range(2):
            assert scip_typescript_unavailable_reason(which=_found, runner=runner) is None
        assert len(ran) == 2
