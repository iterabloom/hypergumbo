# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-typescript invocation and what it is asked to index — no real binary."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

import pytest

from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_lang_scip_typescript.invoke import (
    REST_COMPILER_OPTIONS,
    ScipTypescriptInvocationFailed,
    ScipTypescriptNoFiles,
    ScipTypescriptNoOutput,
    ScipTypescriptNotInstalled,
    ScipTypescriptRefused,
    index_projects,
    repository_projects,
    run_scip_typescript_index,
    write_rest_project,
)


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _found(name: str, **_: Any) -> Optional[str]:
    return f"/fake/bin/{name}"


def _touch(path: Path, text: str = "{}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestTheRepositorysProjects:
    def test_every_tsconfig_directory_is_a_project_shallowest_first(self, tmp_path: Path) -> None:
        _touch(tmp_path / "packages" / "b" / "tsconfig.json")
        _touch(tmp_path / "tsconfig.json")
        _touch(tmp_path / "packages" / "a" / "tsconfig.json")
        _touch(tmp_path / "zz" / "tsconfig.json")
        root = tmp_path.resolve()
        assert repository_projects(tmp_path) == [
            root, root / "zz", root / "packages" / "a", root / "packages" / "b"]

    def test_a_config_of_another_name_is_not_a_project(self, tmp_path: Path) -> None:
        _touch(tmp_path / "tsconfig.build.json")
        assert repository_projects(tmp_path) == []

    def test_a_jsconfig_is_a_project_given_as_the_file(self, tmp_path: Path) -> None:
        _touch(tmp_path / "web" / "jsconfig.json")
        assert repository_projects(tmp_path) == [tmp_path.resolve() / "web" / "jsconfig.json"]

    def test_a_tsconfig_beside_it_wins(self, tmp_path: Path) -> None:
        _touch(tmp_path / "jsconfig.json")
        _touch(tmp_path / "tsconfig.json")
        assert repository_projects(tmp_path) == [tmp_path.resolve()]

    def test_a_dependencys_config_is_not_a_project(self, tmp_path: Path) -> None:
        _touch(tmp_path / "package.json")  # what makes node_modules installed source
        _touch(tmp_path / "node_modules" / "dep" / "tsconfig.json")
        _touch(tmp_path / "src" / "tsconfig.json")
        assert repository_projects(tmp_path) == [tmp_path.resolve() / "src"]

    def test_every_project_is_absolute(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative project is read against the indexer's own directory."""
        _touch(tmp_path / "repo" / "tsconfig.json")
        monkeypatch.chdir(tmp_path)
        assert all(project.is_absolute() for project in repository_projects(Path("repo")))


class TestTheRestProject:
    def test_it_names_the_files_where_they_are(self, tmp_path: Path) -> None:
        repo, scratch = tmp_path / "repo", tmp_path / "scratch"
        files = [_touch(repo / "b.js", ""), _touch(repo / "lib" / "a.cjs", "")]
        project = write_rest_project(scratch / "rest", files)
        assert project == scratch / "rest"
        config = json.loads((project / "tsconfig.json").read_text())
        assert config["files"] == sorted(str(f.resolve()) for f in files)
        assert config["compilerOptions"] == REST_COMPILER_OPTIONS
        assert config["compilerOptions"]["allowJs"] is True

    def test_nothing_is_written_into_the_repository(self, tmp_path: Path) -> None:
        repo, scratch = tmp_path / "repo", tmp_path / "scratch"
        source = _touch(repo / "a.js", "")
        before = sorted(p.name for p in repo.rglob("*"))
        write_rest_project(scratch / "rest", [source])
        assert sorted(p.name for p in repo.rglob("*")) == before


class TestTheRun:
    def test_missing_binary_raises_not_installed(self, tmp_path: Path) -> None:
        with pytest.raises(ScipTypescriptNotInstalled, match=r"'scip-typescript' is not on PATH$"):
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=lambda n, **_: None)

    def test_a_successful_run_returns_the_index_and_the_argv_is_pinned(self, tmp_path: Path) -> None:
        seen: dict = {}
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        def runner(argv: List[str], **kwargs: Any) -> _Completed:
            seen["argv"], seen["kwargs"] = argv, kwargs
            (scratch / "index.scip").write_bytes(b"\x00scip")
            return _Completed()

        repo = tmp_path / "repo"
        repo.mkdir()
        projects = [repo.resolve(), repo.resolve() / "web"]
        out = run_scip_typescript_index(repo, projects, cwd=scratch, which=_found, runner=runner)
        assert out == b"\x00scip"
        assert seen["argv"] == [
            "/fake/bin/scip-typescript", "index", "--cwd", str(repo.resolve()),
            "--output", str(scratch / "index.scip"), "--no-progress-bar",
            str(repo.resolve()), str(repo.resolve() / "web")]
        # Started in the repository's root, where the compiler looks for
        # ``node_modules/@types``; the index is written to the scratch
        # directory by absolute path.
        assert seen["kwargs"]["cwd"] == str(repo.resolve()) != str(scratch)
        assert seen["kwargs"]["timeout"] == 900.0

    @pytest.mark.parametrize("flag", [
        "--yarn-workspaces", "--yarn-berry-workspaces", "--pnpm-workspaces", "--infer-tsconfig",
    ])
    def test_the_flags_that_launch_programs_or_write_are_never_passed(
        self, tmp_path: Path, flag: str,
    ) -> None:
        seen: List[List[str]] = []

        def runner(argv: List[str], **kwargs: Any) -> _Completed:
            seen.append(argv)
            (tmp_path / "index.scip").write_bytes(b"x")
            return _Completed()

        run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found, runner=runner)
        assert flag not in seen[0]

    def test_the_child_runs_with_the_path_outside_the_repository(self, tmp_path: Path) -> None:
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
        environ = {"PATH": os.pathsep.join([".", str(repo), "/opt/node/bin"]), "NODE_PATH": "/n",
                   "NODE_OPTIONS": "--max-old-space-size=5000",
                   "XDG_DATA_HOME": str(tmp_path / "data")}
        run_scip_typescript_index(repo, [repo], cwd=tmp_path, which=_found, runner=runner,
                                  environ=environ)
        assert seen["env"] == {**environ, "PATH": "/opt/node/bin"}

    def test_the_heap_limit_is_set_from_the_machine(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr("hypergumbo_core.node_memory.machine_memory_mb", lambda: 12288)
        seen: dict = {}

        def runner(argv: List[str], **kwargs: Any) -> _Completed:
            seen.update(kwargs)
            (tmp_path / "index.scip").write_bytes(b"x")
            return _Completed()

        run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found, runner=runner, environ={})
        assert seen["env"]["NODE_OPTIONS"] == "--max-old-space-size=8192"

    @pytest.mark.parametrize("tool", ["scip-typescript", "node"])
    def test_a_tool_inside_the_repository_is_refused_and_nothing_runs(
        self, tmp_path: Path, tool: str,
    ) -> None:
        repo, outside = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        outside.mkdir()
        (repo / tool).write_text("#!/bin/sh\n")
        (outside / tool).symlink_to(repo / tool)
        ran: List[List[str]] = []

        def which(name: str, **_: Any) -> Optional[str]:
            return str(outside / name) if name == tool else f"/fake/bin/{name}"

        with pytest.raises(ScipTypescriptRefused, match="inside the analysed repository"):
            run_scip_typescript_index(repo, [repo], cwd=tmp_path, which=which,
                                      runner=lambda argv, **kw: ran.append(argv))
        assert ran == []

    def test_a_binary_that_cannot_be_launched_is_not_installed(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise FileNotFoundError(2, "No such file or directory", argv[0])

        with pytest.raises(ScipTypescriptNotInstalled, match="could not launch"):
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                                      runner=runner)

    def test_non_zero_exit_carries_stderr_and_code(self, tmp_path: Path) -> None:
        with pytest.raises(ScipTypescriptInvocationFailed) as excinfo:
            run_scip_typescript_index(
                tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                runner=lambda argv, **kw: _Completed(returncode=3, stderr=b"boom"))
        assert excinfo.value.returncode == 3 and excinfo.value.stderr == b"boom"

    def test_no_files_is_its_own_answer(self, tmp_path: Path) -> None:
        said = b"error: no files got indexed. To fix this problem, ..."
        with pytest.raises(ScipTypescriptNoFiles):
            run_scip_typescript_index(
                tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                runner=lambda argv, **kw: _Completed(returncode=1, stdout=said))

    def test_the_same_line_after_an_exception_is_a_failure(self, tmp_path: Path) -> None:
        """A config the compiler cannot parse raises inside the indexer, which
        then prints the no-files line too."""
        said = b"error: no files got indexed. To fix this problem, ..."
        trace = b"main.js:166\n        throw new Error(x);\n        ^\n\nError: bad\n    at loadConfigFile (main.js:166:15)\n"
        with pytest.raises(ScipTypescriptInvocationFailed):
            run_scip_typescript_index(
                tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                runner=lambda argv, **kw: _Completed(returncode=1, stdout=said, stderr=trace))

    def test_a_timeout_is_an_invocation_failure(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, 1.0, stderr=b"slow")

        with pytest.raises(ScipTypescriptInvocationFailed, match="timed out") as excinfo:
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                                      runner=runner, timeout_sec=1.0)
        assert excinfo.value.returncode is None and excinfo.value.stderr == b"slow"

    def test_a_timeout_with_no_captured_stderr(self, tmp_path: Path) -> None:
        def runner(argv: List[str], **kw: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, 1.0)

        with pytest.raises(ScipTypescriptInvocationFailed) as excinfo:
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found, runner=runner)
        assert excinfo.value.stderr == b""

    def test_exit_zero_without_an_index_is_no_output(self, tmp_path: Path) -> None:
        with pytest.raises(ScipTypescriptNoOutput, match="wrote no"):
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                                      runner=lambda argv, **kw: _Completed())

    def test_out_of_memory_stops_the_run_and_names_the_remedy(self, tmp_path: Path) -> None:
        oom = b"FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory"
        with pytest.raises(MemoryPressureError, match="NODE_OPTIONS=--max-old-space-size"):
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                                      runner=lambda argv, **kw: _Completed(returncode=134, stderr=oom))
        with pytest.raises(ScipTypescriptInvocationFailed) as other:
            run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found,
                                      runner=lambda argv, **kw: _Completed(returncode=1, stderr=b"boom"))
        assert "NODE_OPTIONS" not in str(other.value)

    def test_with_no_runner_the_launch_goes_through_the_analyser_backend_zone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The default launcher is the declared zone wrapper, never a bare
        ``subprocess.run`` the self-proof cannot see."""
        import hypergumbo_lang_scip_typescript.invoke as invoke_mod

        seen: List[List[str]] = []

        def wrapper(argv: List[str], **kwargs: Any) -> _Completed:
            seen.append(argv)
            (tmp_path / "index.scip").write_bytes(b"\x01")
            return _Completed()

        monkeypatch.setattr(invoke_mod, "backend_index_scip_typescript", wrapper)
        assert run_scip_typescript_index(tmp_path, [tmp_path], cwd=tmp_path, which=_found) == b"\x01"
        assert seen and seen[0][1] == "index"


class TestOneBadConfigDoesNotLoseTheRest:
    def _invoke(self, bad: set, calls: List[List[str]]):
        def invoke(repo_root: Path, projects, *, cwd: Path, output_name: str = "index.scip") -> bytes:
            names = [p.name for p in projects]
            calls.append(names)
            if any(name in bad for name in names):
                raise ScipTypescriptInvocationFailed("exited 1", b"trace", returncode=1)
            if names == ["empty"]:
                raise ScipTypescriptNoFiles("nothing")
            return ("<" + ",".join(names) + ">").encode()
        return invoke

    def test_projects_that_index_together_are_one_run(self, tmp_path: Path) -> None:
        calls: List[List[str]] = []
        logged: List[str] = []
        out = index_projects(tmp_path, [tmp_path / "a", tmp_path / "b"], cwd=tmp_path,
                             log=logged.append, invoke=self._invoke(set(), calls))
        assert out == b"<a,b>" and calls == [["a", "b"]] and logged == []

    def test_no_project_is_no_run(self, tmp_path: Path) -> None:
        calls: List[List[str]] = []
        assert index_projects(tmp_path, [], cwd=tmp_path, log=lambda m: None,
                              invoke=self._invoke(set(), calls)) == b""
        assert calls == []

    def test_a_failed_run_is_retried_one_project_at_a_time(self, tmp_path: Path) -> None:
        calls: List[List[str]] = []
        logged: List[str] = []
        projects = [tmp_path / n for n in ("a", "bad", "empty", "c")]
        out = index_projects(tmp_path, projects, cwd=tmp_path, log=logged.append,
                             invoke=self._invoke({"bad"}, calls))
        assert out == b"<a><c>"
        assert calls == [["a", "bad", "empty", "c"], ["a"], ["bad"], ["empty"], ["c"]]
        assert len(logged) == 2 and "one at a time" in logged[0]
        assert str(tmp_path / "bad") in logged[1]
        # each line carries what the tool printed last, not only "exited 1"
        assert "(exited 1 | stderr-tail: trace)" in logged[0]
        assert logged[1].endswith("exited 1 | stderr-tail: trace")

    def test_each_single_run_writes_its_own_file(self, tmp_path: Path) -> None:
        names: List[str] = []

        def invoke(repo_root: Path, projects, *, cwd: Path, output_name: str = "index.scip") -> bytes:
            names.append(output_name)
            if len(projects) > 1:
                raise ScipTypescriptNoOutput("none", b"")
            return b"x"

        index_projects(tmp_path, [tmp_path / "a", tmp_path / "b"], cwd=tmp_path,
                       log=lambda m: None, invoke=invoke)
        assert names == ["index.scip", "index-0.scip", "index-1.scip"]

    def test_a_single_project_that_fails_is_reported_not_retried(self, tmp_path: Path) -> None:
        calls: List[List[str]] = []
        logged: List[str] = []
        out = index_projects(tmp_path, [tmp_path / "bad"], cwd=tmp_path, log=logged.append,
                             invoke=self._invoke({"bad"}, calls))
        assert out == b"" and calls == [["bad"]] and len(logged) == 1
        assert logged[0].endswith(f"{tmp_path / 'bad'}: exited 1 | stderr-tail: trace")

    def test_projects_with_no_file_are_an_empty_index(self, tmp_path: Path) -> None:
        calls: List[List[str]] = []
        logged: List[str] = []
        assert index_projects(tmp_path, [tmp_path / "empty"], cwd=tmp_path, log=logged.append,
                              invoke=self._invoke(set(), calls)) == b""
        assert logged == []

    def test_a_missing_binary_is_not_swallowed(self, tmp_path: Path) -> None:
        def invoke(repo_root: Path, projects, *, cwd: Path, output_name: str = "index.scip") -> bytes:
            raise ScipTypescriptNotInstalled("not on PATH")

        with pytest.raises(ScipTypescriptNotInstalled):
            index_projects(tmp_path, [tmp_path / "a", tmp_path / "b"], cwd=tmp_path,
                           log=lambda m: None, invoke=invoke)

    def test_the_default_invoker_is_the_real_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_lang_scip_typescript.invoke as invoke_mod

        monkeypatch.setattr(invoke_mod, "run_scip_typescript_index",
                            lambda repo_root, projects, *, cwd: b"real")
        assert index_projects(tmp_path, [tmp_path], cwd=tmp_path, log=lambda m: None) == b"real"
