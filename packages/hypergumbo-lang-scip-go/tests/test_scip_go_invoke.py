# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-go invocation and what the Go toolchain is told: no real binary."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

import pytest

from hypergumbo_core.backend_runner import (
    IndexerFailed,
    IndexerMissing,
    IndexerRefused,
    IndexerWroteNothing,
)
from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_scip_go.invoke import (
    GO_SETTINGS,
    build_cache_directory,
    go_environment,
    index_modules,
    run_scip_go_index,
    stated_reason,
)
from hypergumbo_lang_scip_go.modules import ModuleDir


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _found(name: str, **_: Any) -> Optional[str]:
    return f"/fake/bin/{name}"


@pytest.fixture(autouse=True)
def _own_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """hypergumbo's cache directory, in the test's own folder."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    return tmp_path / "xdg-cache" / "hypergumbo"


class TestWhatGoIsTold:
    def test_the_settings_are_the_ones_that_stop_downloads_compilers_and_writes(self) -> None:
        assert GO_SETTINGS == {
            "GOPROXY": "off", "GOSUMDB": "off", "GONOPROXY": "none", "GOVCS": "*:off",
            "GOTOOLCHAIN": "local", "CGO_ENABLED": "0", "GOFLAGS": "-buildvcs=false", "GOWORK": "off",
        }

    def test_they_replace_the_users_own_and_everything_else_passes(self, tmp_path: Path) -> None:
        user = {"GOFLAGS": "-mod=mod -toolexec=/x", "GOPROXY": "https://proxy.example", "CGO_ENABLED": "1",
                "GOWORK": "/w/go.work", "GONOPROXY": "corp.example/*", "GOVCS": "*:all",
                "GOMODCACHE": "/home/u/go/pkg/mod", "HOME": "/home/u"}
        child = go_environment(user, tmp_path / "bc")
        assert {key: child[key] for key in GO_SETTINGS} == GO_SETTINGS
        assert child["GOCACHE"] == str(tmp_path / "bc")
        assert child["GOMODCACHE"] == "/home/u/go/pkg/mod" and child["HOME"] == "/home/u"
        assert user["GOFLAGS"] == "-mod=mod -toolexec=/x"  # the caller's mapping is not changed

    def test_the_build_cache_is_under_hypergumbos_cache_directory(self, tmp_path: Path, _own_cache: Path) -> None:
        assert build_cache_directory(tmp_path / "scratch") == _own_cache / "go-build"
        assert (_own_cache / "go-build").is_dir()

    def test_where_that_cannot_be_made_it_is_in_the_scratch_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        blocker = tmp_path / "a-file"
        blocker.write_text("")
        monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))
        assert build_cache_directory(tmp_path / "scratch") == tmp_path / "scratch" / "go-build"


class TestTheReasonScipGoStates:
    def test_an_error_line_is_the_reason(self) -> None:
        stderr = (b"error: err: exit status 1: stderr: go: go.mod requires go >= 1.99 "
                  b"(running go 1.27.5; GOTOOLCHAIN=local)\n")
        assert stated_reason(stderr).startswith("error: err: exit status 1: stderr: go: go.mod requires go >= 1.99")

    def test_a_panic_is_named_by_its_first_line_not_its_stack(self) -> None:
        stderr = (b"panic: runtime error: invalid memory address or nil pointer dereference\n"
                  b"[signal SIGSEGV: segmentation violation code=0x1 addr=0x8 pc=0x9bd724]\n\n"
                  b"goroutine 1 [running]:\nmain.main()\n\t/x/main.go:67 +0xbf\n")
        assert stated_reason(stderr) == "panic: runtime error: invalid memory address or nil pointer dereference"

    def test_output_with_neither_states_none(self) -> None:
        assert stated_reason(b"Loading Packages\n") == "" and stated_reason(b"") == ""


class TestTheRun:
    def test_missing_binary_raises_not_installed(self, tmp_path: Path) -> None:
        with pytest.raises(IndexerMissing, match=r"'scip-go' is not on PATH$"):
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=lambda n, **_: None)

    def test_missing_go_raises_not_installed_and_nothing_runs(self, tmp_path: Path) -> None:
        ran: List[List[str]] = []

        def which(name: str, **_: Any) -> Optional[str]:
            return None if name == "go" else f"/fake/bin/{name}"

        with pytest.raises(IndexerMissing, match=r"'go' is not on PATH"):
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=which,
                              runner=lambda argv, **kw: ran.append(argv))
        assert ran == []

    def test_a_successful_run_returns_the_index_and_the_argv_is_pinned(self, tmp_path: Path) -> None:
        seen: dict = {}
        scratch, repo = tmp_path / "scratch", tmp_path / "repo"
        scratch.mkdir()
        (repo / "tools").mkdir(parents=True)

        def runner(argv: List[str], **kwargs: Any) -> _Completed:
            seen["argv"], seen["kwargs"] = argv, kwargs
            (scratch / "index.scip").write_bytes(b"\x00scip")
            return _Completed()

        out = run_scip_go_index(repo, repo / "tools", cwd=scratch, which=_found, runner=runner)
        assert out == b"\x00scip"
        assert seen["argv"] == [
            "/fake/bin/scip-go", "index", "--module-root", str((repo / "tools").resolve()),
            "--module-version", "0", "--output", str(scratch / "index.scip"), "./..."]
        # In the scratch directory: scip-go asks git about its own directory.
        assert seen["kwargs"]["cwd"] == str(scratch) and seen["kwargs"]["timeout"] == 900.0

    def test_the_child_gets_the_outside_path_and_the_go_settings(self, tmp_path: Path, _own_cache: Path) -> None:
        seen: dict = {}
        repo = tmp_path / "repo"
        repo.mkdir()

        def runner(argv: List[str], **kwargs: Any) -> _Completed:
            seen.update(kwargs)
            (tmp_path / "index.scip").write_bytes(b"x")
            return _Completed()

        # XDG_DATA_HOME: where hypergumbo's own backend programs would be. Named
        # here, and empty, so the PATH below does not depend on what this machine
        # has installed.
        environ = {"PATH": os.pathsep.join([".", str(repo), "/opt/go/bin"]), "GOFLAGS": "-mod=mod",
                   "GOMODCACHE": "/m", "XDG_DATA_HOME": str(tmp_path / "data")}
        run_scip_go_index(repo, repo, cwd=tmp_path, which=_found, runner=runner, environ=environ)
        assert seen["env"] == {**environ, **GO_SETTINGS, "PATH": "/opt/go/bin",
                               "GOCACHE": str(_own_cache / "go-build")}

    @pytest.mark.parametrize("tool", ["scip-go", "go"])
    def test_a_tool_inside_the_repository_is_refused_and_nothing_runs(self, tmp_path: Path, tool: str) -> None:
        repo, outside = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        outside.mkdir()
        (repo / tool).write_text("#!/bin/sh\n")
        (outside / tool).symlink_to(repo / tool)
        ran: List[List[str]] = []

        def which(name: str, **_: Any) -> Optional[str]:
            return str(outside / name) if name == tool else f"/fake/bin/{name}"

        with pytest.raises(IndexerRefused, match="inside the analysed repository"):
            run_scip_go_index(repo, repo, cwd=tmp_path, which=which,
                              runner=lambda argv, **kw: ran.append(argv))
        assert ran == []

    def test_a_binary_that_cannot_be_launched_is_not_installed(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise FileNotFoundError(2, "No such file or directory", argv[0])

        with pytest.raises(IndexerMissing, match="could not launch"):
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found, runner=runner)

    def test_a_failure_scip_go_explains_carries_its_line_and_no_stack(self, tmp_path: Path) -> None:
        stderr = b"error: err: exit status 1: stderr: go: go.mod requires go >= 1.99\n"
        with pytest.raises(IndexerFailed, match=r"exited 1 on .*: error: err: exit status 1") as info:
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=1, stderr=stderr))
        assert info.value.returncode == 1 and info.value.printed == b""

    def test_a_failure_it_does_not_explain_carries_what_it_printed(self, tmp_path: Path) -> None:
        with pytest.raises(IndexerFailed, match=r"exited 3 on [^:]*$") as info:
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=3, stderr=b"killed"))
        assert info.value.printed == b"killed"

    def test_out_of_memory_stops_the_run(self, tmp_path: Path) -> None:
        said = b"fatal error: runtime: out of memory"
        with pytest.raises(MemoryPressureError, match="scip-go ran out of memory"):
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=2, stderr=said))

    def test_a_timeout_is_an_invocation_failure(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, 5.0, stderr=b"slow")

        with pytest.raises(IndexerFailed, match="timed out after 5s") as info:
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found, runner=runner, timeout_sec=5.0)
        assert info.value.printed == b"slow" and info.value.returncode is None

    def test_a_timeout_with_no_captured_stderr(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, 5.0)

        with pytest.raises(IndexerFailed) as info:
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found, runner=runner)
        assert info.value.printed == b""

    def test_exit_zero_without_an_index_is_no_output(self, tmp_path: Path) -> None:
        with pytest.raises(IndexerWroteNothing, match="wrote no"):
            run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed())

    def test_with_no_runner_the_launch_goes_through_the_analyser_backend_zone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The default launcher is the declared zone wrapper, never a bare
        ``subprocess.run`` the self-proof cannot see."""
        import hypergumbo_lang_scip_go.invoke as invoke_mod

        seen: List[List[str]] = []

        def wrapper(argv: List[str], **kwargs: Any) -> _Completed:
            seen.append(argv)
            (tmp_path / "index.scip").write_bytes(b"\x01")
            return _Completed()

        monkeypatch.setattr(invoke_mod, "backend_index_scip_go", wrapper)
        assert run_scip_go_index(tmp_path, tmp_path, cwd=tmp_path, which=_found) == b"\x01"
        assert seen and seen[0][1] == "index"


def _index_bytes(path: str) -> bytes:
    index = scip_pb2.Index()
    index.documents.add().relative_path = path
    return bytes(index.SerializeToString())


def _paths(joined: bytes) -> List[str]:
    index = scip_pb2.Index()
    index.ParseFromString(joined)
    return [document.relative_path for document in index.documents]


class TestOneModuleOneRun:
    def _modules(self, root: Path, *relatives: str) -> List[ModuleDir]:
        return [ModuleDir(f"example.com/m/{rel}" if rel else "example.com/m", root / rel, rel) for rel in relatives]

    def test_each_module_is_run_by_itself_and_placed_in_the_repository(self, tmp_path: Path) -> None:
        calls: List[tuple] = []

        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            calls.append((module_root, output_name))
            return _index_bytes("main.go")

        logged: List[str] = []
        joined = index_modules(tmp_path, self._modules(tmp_path, "", "tools"), cwd=tmp_path,
                               log=logged.append, invoke=invoke)
        assert calls == [(tmp_path, "index-0.scip"), (tmp_path / "tools", "index-1.scip")]
        assert _paths(joined) == ["main.go", "tools/main.go"] and logged == []

    def test_a_module_that_fails_loses_only_itself_and_is_reported_once(self, tmp_path: Path) -> None:
        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            if module_root.name in {"a", "b"}:
                raise IndexerFailed(f"scip-go index exited 1 on {module_root}: error: no", b"", returncode=1)
            if module_root.name == "c":
                raise IndexerWroteNothing("wrote nothing", b"tail of what it printed")
            return _index_bytes("ok.go")

        logged: List[str] = []
        joined = index_modules(tmp_path, self._modules(tmp_path, "", "a", "b", "c"), cwd=tmp_path,
                               log=logged.append, invoke=invoke)
        assert _paths(joined) == ["ok.go"]
        assert len(logged) == 1
        assert logged[0].startswith("scip-go could not index 3 of 4 module(s) (a, b, c): scip-go index exited 1 on ")
        assert logged[0].endswith("error: no")

    def test_more_than_five_failures_are_counted_not_listed(self, tmp_path: Path) -> None:
        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            raise IndexerWroteNothing("wrote nothing", b"said this")

        logged: List[str] = []
        relatives = [f"m{n}" for n in range(7)]
        assert index_modules(tmp_path, self._modules(tmp_path, *relatives), cwd=tmp_path,
                             log=logged.append, invoke=invoke) == b""
        assert "(m0, m1, m2, m3, m4 and 2 more): wrote nothing | stderr-tail: said this" in logged[0]

    def test_the_root_module_is_named_by_a_dot(self, tmp_path: Path) -> None:
        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            raise IndexerWroteNothing("wrote nothing", b"")

        logged: List[str] = []
        index_modules(tmp_path, self._modules(tmp_path, ""), cwd=tmp_path, log=logged.append, invoke=invoke)
        assert logged == ["scip-go could not index 1 of 1 module(s) (.): wrote nothing"]

    def test_modules_past_the_time_budget_are_not_started_and_are_named(self, tmp_path: Path) -> None:
        ran: List[str] = []
        ticks = iter([0.0, 0.0, 40.0, 100.0, 100.0])  # the start, then one reading before each module

        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            ran.append(module_root.name)
            return _index_bytes("ok.go")

        logged: List[str] = []
        joined = index_modules(tmp_path, self._modules(tmp_path, "a", "b", "c", "d"), cwd=tmp_path,
                               log=logged.append, invoke=invoke, budget_sec=60.0, clock=lambda: next(ticks))
        assert ran == ["a", "b"] and _paths(joined) == ["a/ok.go", "b/ok.go"]
        assert logged == ["scip-go did not index 2 of 4 module(s) (c, d): the earlier modules used the 60s "
                          "this backend gives one repository"]

    def test_the_budget_is_half_an_hour(self) -> None:
        from hypergumbo_lang_scip_go.invoke import RUN_BUDGET_SEC

        assert RUN_BUDGET_SEC == 1800.0

    def test_no_module_is_no_run(self, tmp_path: Path) -> None:
        assert index_modules(tmp_path, [], cwd=tmp_path, log=lambda m: None,
                             invoke=lambda *a, **k: pytest.fail("ran")) == b""

    def test_a_missing_binary_is_not_swallowed(self, tmp_path: Path) -> None:
        def invoke(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            raise IndexerMissing("gone")

        with pytest.raises(IndexerMissing):
            index_modules(tmp_path, self._modules(tmp_path, ""), cwd=tmp_path, log=lambda m: None, invoke=invoke)

    def test_the_default_invoker_is_the_real_one(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import hypergumbo_lang_scip_go.invoke as invoke_mod

        seen: List[Path] = []

        def real(repo_root: Path, module_root: Path, *, cwd: Path, output_name: str) -> bytes:
            seen.append(module_root)
            return _index_bytes("x.go")

        monkeypatch.setattr(invoke_mod, "run_scip_go_index", real)
        assert _paths(index_modules(tmp_path, self._modules(tmp_path, ""), cwd=tmp_path, log=lambda m: None)) == ["x.go"]
        assert seen == [tmp_path]
