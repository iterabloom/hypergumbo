# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-go backend.

The binary probe is a lookup of ``scip-go`` and of ``go`` outside the analysed
repository, then ``scip-go --version`` through the ``repo_inspection`` zone's
wrapper; the integration probe is an ``importlib`` lookup. Both take injectable
callables. The tests of the answer kept per process run small shell scripts
they write themselves, so none needs scip-go or Go.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pytest

from hypergumbo_core.scip_go_install import (
    SCIP_GO_BINARY,
    SCIP_GO_INTEGRATION_MODULE,
    SCIP_GO_MODULE,
    SCIP_GO_PINNED_VERSION,
    is_scip_go_available,
    is_scip_go_integration_installed,
    scip_go_unavailable_reason,
)


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _found(name: str, **_: Any) -> Optional[str]:
    return f"/fake/bin/{name}"


class TestTheBinaryProbe:
    def test_the_constants_name_the_pinned_module(self) -> None:
        assert SCIP_GO_BINARY == "scip-go"
        assert SCIP_GO_MODULE == "github.com/scip-code/scip-go"
        assert SCIP_GO_PINNED_VERSION == "0.2.10"
        assert SCIP_GO_INTEGRATION_MODULE == "hypergumbo_lang_scip_go"

    def test_missing_binary_is_unavailable_without_running_anything(self) -> None:
        calls: list[list[str]] = []
        assert is_scip_go_available(which=lambda n, **_: None, runner=lambda argv, **kw: calls.append(argv)) is False
        assert calls == []

    def test_a_working_binary_is_available_and_go_is_not_started(self) -> None:
        seen: list[list[str]] = []

        def runner(argv: list[str], **kwargs: Any) -> _Completed:
            seen.append(argv)
            return _Completed(stdout=b"0.2.10\n")

        assert is_scip_go_available(which=_found, runner=runner) is True
        assert seen == [["/fake/bin/scip-go", "--version"]]

    def test_a_missing_go_is_a_reason_that_names_it(self) -> None:
        """scip-go answers ``--version`` without Go, and cannot index without it."""
        ran: list[Any] = []
        reason = scip_go_unavailable_reason(
            environ={"PATH": "/usr/bin"}, which=lambda n, **_: None if n == "go" else f"/usr/bin/{n}",
            runner=lambda argv, **kw: ran.append(argv))
        assert reason == "'go' is not on PATH, and scip-go needs the Go toolchain"
        assert ran == []

    def test_a_broken_binary_a_timeout_and_an_oserror_are_unavailable(self) -> None:
        def timeout(argv: list[str], **kw: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, 5.0)

        def oserror(argv: list[str], **kw: Any) -> _Completed:
            raise OSError("boom")

        for runner in (lambda argv, **kw: _Completed(returncode=1), timeout, oserror):
            assert is_scip_go_available(which=_found, runner=runner) is False


class TestTheProbeRunsNothingOfTheRepository:
    """Both programs are found outside the analysed repository, and the probe
    runs from the filesystem root with that ``PATH``."""

    def test_the_probe_runs_outside_the_repository_with_an_outside_path(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / "bin").mkdir(parents=True)
        asked: list[tuple[str, str]] = []
        seen: dict[str, Any] = {}

        def which(name: str, path: str = "") -> Optional[str]:
            asked.append((name, path))
            return f"/usr/bin/{name}"

        def runner(argv: list[str], **kwargs: Any) -> _Completed:
            seen.update(kwargs, argv=argv)
            return _Completed()

        # XDG_DATA_HOME: where hypergumbo's own backend programs would be. Named
        # here, and empty, so the PATH below does not depend on this machine.
        environ = {"PATH": os.pathsep.join([".", "", "bin", str(repo / "bin"), "/usr/bin"]),
                   "XDG_DATA_HOME": str(tmp_path / "data")}
        assert is_scip_go_available(repo_root=repo, environ=environ, which=which, runner=runner) is True
        assert asked == [("scip-go", "/usr/bin"), ("go", "/usr/bin")]
        assert seen["argv"] == ["/usr/bin/scip-go", "--version"]
        assert seen["env"]["PATH"] == "/usr/bin"
        assert seen["cwd"] == os.path.abspath(os.sep)  # the filesystem root
        assert seen["timeout"] == 5.0

    @pytest.mark.parametrize("tool", ["scip-go", "go"])
    def test_a_tool_that_resolves_inside_the_repository_is_refused(self, tmp_path: Path, tool: str) -> None:
        """A directory outside the repository holding a link into it."""
        repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        bin_dir.mkdir()
        (repo / tool).write_text("#!/bin/sh\n")
        (bin_dir / tool).symlink_to(repo / tool)
        ran: list[list[str]] = []

        def which(name: str, path: str = "") -> Optional[str]:
            return str(bin_dir / name) if name == tool else f"/usr/bin/{name}"

        reason = scip_go_unavailable_reason(
            repo_root=repo, environ={"PATH": str(bin_dir)}, which=which,
            runner=lambda argv, **kw: ran.append(argv))
        assert reason is not None and "inside the analysed repository" in reason and f"'{tool}'" in reason
        assert ran == []

    def test_the_reasons(self) -> None:
        """Control: the reason is None exactly when the probe says available."""
        environ = {"PATH": "/usr/bin"}
        assert scip_go_unavailable_reason(environ=environ, which=lambda n, **_: None) == "'scip-go' is not on PATH"
        assert scip_go_unavailable_reason(
            environ=environ, which=_found, runner=lambda argv, **kw: _Completed(returncode=3),
        ) == "'/fake/bin/scip-go --version' exited 3"
        assert scip_go_unavailable_reason(
            environ=environ, which=_found, runner=lambda argv, **kw: _Completed()) is None


def test_the_integration_probe_asks_importlib_for_the_package() -> None:
    asked: list[str] = []
    assert is_scip_go_integration_installed(find_spec=lambda name: asked.append(name) or object()) is True
    assert is_scip_go_integration_installed(find_spec=lambda name: None) is False
    assert asked == ["hypergumbo_lang_scip_go"]


class TestOneProbePerProcess:
    """The default runner's answer is kept per (binary, go, PATH): a run asks
    twice (the resolved backend set, then the gate) and probes once."""

    def _tools(self, tmp_path: Path, answer: int) -> "tuple[Path, Path]":
        tools, count = tmp_path / "tools", tmp_path / "count"
        tools.mkdir()
        (tools / "scip-go").write_text(f'#!/bin/sh\necho x >> "{count}"\nexit {answer}\n')
        (tools / "go").write_text(f'#!/bin/sh\necho go-ran >> "{count}"\n')
        for name in ("scip-go", "go"):
            (tools / name).chmod(0o755)
        return tools, count

    def test_the_same_programs_and_path_are_probed_once(self, tmp_path: Path) -> None:
        tools, count = self._tools(tmp_path, 0)
        environ = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin"])}
        for _ in range(3):
            assert scip_go_unavailable_reason(repo_root=tmp_path / "repo", environ=environ) is None
        assert count.read_text().split() == ["x"]
        # Another PATH is another key, the programs the same: probed again.
        other = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin", str(tmp_path / "x")])}
        assert scip_go_unavailable_reason(environ=other) is None
        assert count.read_text().split() == ["x", "x"]

    def test_a_failed_answer_is_kept_too(self, tmp_path: Path) -> None:
        tools, count = self._tools(tmp_path, 4)
        environ = {"PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin"])}
        first = scip_go_unavailable_reason(environ=environ)
        assert first is not None and first.endswith("exited 4")
        assert scip_go_unavailable_reason(environ=environ) == first
        assert count.read_text().split() == ["x"]

    def test_an_injected_runner_is_never_kept(self) -> None:
        ran: list[Any] = []
        for _ in range(2):
            assert scip_go_unavailable_reason(
                which=_found, runner=lambda argv, **_kw: ran.append(argv) or _Completed()) is None
        assert len(ran) == 2
