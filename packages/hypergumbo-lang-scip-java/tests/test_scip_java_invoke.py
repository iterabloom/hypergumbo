# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/invoke.py
"""The scip-java launch: which build, which goals, which environment, and each way it ends.

Every test runs the launch code with the launcher ABSENT (``which`` returns
nothing) or with a FAKE runner that records the call and writes, or does not
write, the index. The real launcher runs only in the scheduled job and in the
recordings (``recorded_scip_java_0_14_2``).
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_lang_scip_java.invoke import (
    GRADLE,
    GRADLE_ARGUMENTS,
    MAVEN,
    MAVEN_ARGUMENTS,
    ScipJavaInvocationFailed,
    ScipJavaNoBuild,
    ScipJavaNoOutput,
    ScipJavaNotInstalled,
    ScipJavaRefused,
    build_arguments,
    build_tool_of,
    maven_proxy_settings,
    run_scip_java_index,
)

PROXY = {"https_proxy": "http://10.0.0.1:3128", "no_proxy": "localhost,.internal,10.0.0.0/8"}


@dataclass
class _Completed:
    returncode: int = 0
    stdout: bytes = b""


class _Fake:
    """A runner that records its call and writes ``index`` at ``--output``."""

    def __init__(self, *, index: Optional[bytes] = b"SCIP", returncode: int = 0,
                 output: bytes = b"") -> None:
        self.index, self.returncode, self.output = index, returncode, output
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, argv: List[str], **kwargs: Any) -> _Completed:
        self.calls.append({"argv": argv, **kwargs})
        if self.index is not None:
            Path(argv[argv.index("--output") + 1]).write_bytes(self.index)
        return _Completed(self.returncode, self.output)


class _Shards:
    """``index`` fails, leaves two shards and no index; ``aggregate`` writes
    ``aggregate_writes`` at ``--output`` (nothing when None) or times out."""

    def __init__(self, *, aggregate_writes: Optional[bytes], hangs: bool = False) -> None:
        self.aggregate_writes, self.hangs = aggregate_writes, hangs
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, argv: List[str], **kwargs: Any) -> _Completed:
        self.calls.append({"argv": argv, **kwargs})
        if argv[1] == "index":
            root = Path(argv[argv.index("--targetroot") + 1])
            for name in ("app/A.java.scip", "lib/B.kt.scip"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b"")
            (root / "lib" / "notes.txt").write_text("")
            return _Completed(1, b"TASK FAILED")
        if self.hangs:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if self.aggregate_writes is not None:
            Path(argv[argv.index("--output") + 1]).write_bytes(self.aggregate_writes)
        return _Completed(0, b"Aggregated 2/2 SCIP shards (100%)")


def _repo(tmp_path: Path, *files: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in files:
        (repo / name).write_text("")
    return repo


def _run(tmp_path: Path, repo: Path, fake: Any, *, environ: Optional[dict] = None,
         log: Optional[list] = None) -> bytes:
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return run_scip_java_index(
        repo, scratch=scratch, log=(log if log is not None else []).append,
        environ=environ if environ is not None else {}, which=lambda n, **_: f"/bin/{n}", runner=fake)


class TestWhichBuild:
    @pytest.mark.parametrize("name,tool", [
        ("pom.xml", MAVEN), ("build.gradle", GRADLE), ("build.gradle.kts", GRADLE),
        ("settings.gradle", GRADLE), ("settings.gradle.kts", GRADLE),
    ])
    def test_the_file_at_the_root_names_the_tool(self, tmp_path: Path, name: str, tool: str) -> None:
        assert build_tool_of(_repo(tmp_path, name)) == tool

    def test_both_builds_choose_maven_and_say_so(self, tmp_path: Path) -> None:
        logged: List[str] = []
        assert build_tool_of(_repo(tmp_path, "pom.xml", "build.gradle"), log=logged.append) == MAVEN
        assert len(logged) == 1 and "indexing through Maven" in logged[0]

    def test_no_build_is_refused(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        (repo / "sub").mkdir()
        (repo / "sub" / "pom.xml").write_text("")  # not at the root
        with pytest.raises(ScipJavaNoBuild, match="no pom\\.xml"):
            build_tool_of(repo)


class TestTheProxy:
    def test_maven_gets_a_settings_document(self) -> None:
        assert maven_proxy_settings({}) is None
        text = maven_proxy_settings(PROXY)
        assert text == (
            "<settings><proxies><proxy><id>hypergumbo-https</id><active>true</active>"
            "<protocol>https</protocol><host>10.0.0.1</host><port>3128</port>"
            "<nonProxyHosts>localhost|*.internal</nonProxyHosts></proxy></proxies></settings>\n")
        assert "<nonProxyHosts>" not in (maven_proxy_settings({"https_proxy": "http://p:1"}) or "")


class TestTheGoals:
    def test_maven_stops_at_compiling_the_tests(self, tmp_path: Path) -> None:
        assert build_arguments(MAVEN, tmp_path, {}) == list(MAVEN_ARGUMENTS)
        assert MAVEN_ARGUMENTS[-2:] == ("clean", "test-compile") and "-DskipTests" in MAVEN_ARGUMENTS
        assert not any(goal in MAVEN_ARGUMENTS for goal in ("test", "verify", "package", "install"))

    def test_maven_behind_a_proxy_reads_the_global_settings_file(self, tmp_path: Path) -> None:
        arguments = build_arguments(MAVEN, tmp_path, PROXY)
        assert arguments[:3] == ["--batch-mode", "-gs", str(tmp_path / "maven-proxy-settings.xml")]
        assert "<host>10.0.0.1</host>" in (tmp_path / "maven-proxy-settings.xml").read_text()

    def test_gradle_keeps_scip_javas_goals_and_continues_past_a_failed_module(
        self, tmp_path: Path,
    ) -> None:
        assert build_arguments(GRADLE, tmp_path, PROXY) == list(GRADLE_ARGUMENTS)
        assert GRADLE_ARGUMENTS == ("clean", "scipPrintDependencies", "scipCompileAll", "--continue")
        assert list(tmp_path.iterdir()) == []


class TestTheLaunch:
    def test_an_absent_launcher_runs_nothing(self, tmp_path: Path) -> None:
        fake = _Fake()
        with pytest.raises(ScipJavaNotInstalled, match="'scip-java' is not on PATH"):
            run_scip_java_index(_repo(tmp_path, "pom.xml"), scratch=tmp_path, log=print,
                                environ={}, which=lambda n, **_: None, runner=fake)
        assert fake.calls == []

    def test_no_build_runs_nothing(self, tmp_path: Path) -> None:
        fake = _Fake()
        with pytest.raises(ScipJavaNoBuild):
            _run(tmp_path, _repo(tmp_path), fake)
        assert fake.calls == []

    def test_the_maven_command_line(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "pom.xml")
        fake = _Fake()
        assert _run(tmp_path, repo, fake, environ=PROXY) == b"SCIP"
        (call,) = fake.calls
        scratch = tmp_path / "scratch"
        assert call["argv"] == [
            "/bin/scip-java", "index", "--build-tool", "maven",
            "--output", str(scratch / "index.scip"), "--targetroot", str(scratch / "targetroot"),
            "--", "--batch-mode", "-gs", str(scratch / "maven-proxy-settings.xml"),
            "-DskipTests", "clean", "test-compile",
        ]
        assert call["cwd"] == str(repo) and call["check"] is False and call["timeout"] == 1800.0
        assert call["stdout"] == subprocess.PIPE and call["stderr"] == subprocess.STDOUT
        assert "-Dhttps.proxyHost=10.0.0.1" in call["env"]["JAVA_TOOL_OPTIONS"]

    def test_the_gradle_command_line(self, tmp_path: Path) -> None:
        fake = _Fake()
        _run(tmp_path, _repo(tmp_path, "settings.gradle.kts"), fake)
        argv = fake.calls[0]["argv"]
        assert argv[2:4] == ["--build-tool", "gradle"]
        assert argv[argv.index("--") + 1:] == list(GRADLE_ARGUMENTS)

    def test_a_build_that_fails_in_part_returns_its_index_and_says_so(self, tmp_path: Path) -> None:
        logged: List[str] = []
        out = b"\n".join(f"line {n}".encode() for n in range(40))
        index = _run(tmp_path, _repo(tmp_path, "build.gradle"),
                     _Fake(returncode=1, output=out), log=logged)
        assert index == b"SCIP"
        assert len(logged) == 1 and "exited 1" in logged[0] and "failed in part" in logged[0]
        assert "line 39" in logged[0] and "line 14\n" not in logged[0] and "line 15" in logged[0]

    def test_a_build_that_fails_with_no_index_raises_with_its_last_lines(self, tmp_path: Path) -> None:
        with pytest.raises(ScipJavaInvocationFailed) as info:
            _run(tmp_path, _repo(tmp_path, "pom.xml"),
                 _Fake(index=None, returncode=1, output=b"[ERROR] BUILD FAILURE"))
        assert info.value.returncode == 1 and info.value.output == b"[ERROR] BUILD FAILURE"
        assert "exited 1" in str(info.value) and "BUILD FAILURE" in str(info.value)

    def test_out_of_memory_stops_the_run_shards_or_not(self, tmp_path: Path) -> None:
        with pytest.raises(MemoryPressureError, match="scip-java"):
            _run(tmp_path, _repo(tmp_path, "pom.xml"),
                 _Fake(index=None, returncode=1, output=b"java.lang.OutOfMemoryError: Java heap space"))

    def test_a_failed_build_without_shards_runs_nothing_more(self, tmp_path: Path) -> None:
        """The control for the aggregation tests below: no shard, no second call."""
        fake = _Fake(index=None, returncode=1)
        with pytest.raises(ScipJavaInvocationFailed):
            _run(tmp_path, _repo(tmp_path, "build.gradle"), fake)
        assert len(fake.calls) == 1

    def test_a_failed_build_that_left_shards_is_aggregated(self, tmp_path: Path) -> None:
        """okhttp: ``:okcurl:scipPrintDependencies`` fails, scip-java writes no
        index, and the 672 shards of what compiled are in the targetroot."""
        logged: List[str] = []
        fake = _Shards(aggregate_writes=b"AGGREGATED")
        index = _run(tmp_path, _repo(tmp_path, "build.gradle"), fake, log=logged)
        assert index == b"AGGREGATED"
        scratch = tmp_path / "scratch"
        assert [c["argv"][1] for c in fake.calls] == ["index", "aggregate"]
        assert fake.calls[1]["argv"] == [
            "/bin/scip-java", "aggregate", "--output", str(scratch / "index.scip"),
            "--targetroot", str(scratch / "targetroot")]
        assert fake.calls[1]["cwd"] == str(scratch) and fake.calls[1]["timeout"] == 1800.0
        assert len(logged) == 1 and "exited 1" in logged[0] and "2 SCIP shards" in logged[0]
        assert "TASK FAILED" in logged[0]

    def test_an_aggregation_that_writes_nothing_raises_the_build_failure(
        self, tmp_path: Path,
    ) -> None:
        with pytest.raises(ScipJavaInvocationFailed, match="exited 1") as info:
            _run(tmp_path, _repo(tmp_path, "build.gradle"), _Shards(aggregate_writes=None))
        assert info.value.output == b"TASK FAILED"

    def test_an_aggregation_that_times_out_raises_the_build_failure(self, tmp_path: Path) -> None:
        with pytest.raises(ScipJavaInvocationFailed, match="exited 1"):
            _run(tmp_path, _repo(tmp_path, "build.gradle"), _Shards(aggregate_writes=None, hangs=True))

    def test_exit_zero_with_no_index_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ScipJavaNoOutput) as info:
            _run(tmp_path, _repo(tmp_path, "pom.xml"), _Fake(index=None, output=b"ok"))
        assert info.value.output == b"ok"
        assert str(info.value).endswith("; the build's last lines:\nok")

    def test_exit_zero_with_no_index_and_no_output_says_no_more(self, tmp_path: Path) -> None:
        with pytest.raises(ScipJavaNoOutput) as info:
            _run(tmp_path, _repo(tmp_path, "pom.xml"), _Fake(index=None, output=b""))
        assert "last lines" not in str(info.value)

    def test_a_launch_that_fails_after_the_probe_is_not_installed(self, tmp_path: Path) -> None:
        """Gone, not executable, a bad interpreter line: a named skip, not a crash."""
        def gone(argv: List[str], **kwargs: Any) -> _Completed:
            raise FileNotFoundError(2, "No such file or directory", argv[0])

        with pytest.raises(ScipJavaNotInstalled, match="could not launch") as info:
            _run(tmp_path, _repo(tmp_path, "pom.xml"), gone)
        assert "No such file or directory" in str(info.value)

    def test_an_aggregation_that_cannot_launch_raises_the_build_failure(
        self, tmp_path: Path,
    ) -> None:
        class _Gone(_Shards):
            def __call__(self, argv: List[str], **kwargs: Any) -> _Completed:
                if argv[1] == "aggregate":
                    raise FileNotFoundError(2, "No such file or directory", argv[0])
                return super().__call__(argv, **kwargs)

        with pytest.raises(ScipJavaInvocationFailed, match="exited 1"):
            _run(tmp_path, _repo(tmp_path, "build.gradle"), _Gone(aggregate_writes=None))

    @pytest.mark.parametrize("captured,expected", [(b"partial", b"partial"), (None, b"")])
    def test_a_timeout_raises_with_what_was_captured(
        self, tmp_path: Path, captured: Optional[bytes], expected: bytes,
    ) -> None:
        def hangs(argv: List[str], **kwargs: Any) -> _Completed:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=captured)

        with pytest.raises(ScipJavaInvocationFailed, match="timed out after 1800s") as info:
            _run(tmp_path, _repo(tmp_path, "pom.xml"), hangs)
        assert info.value.output == expected and info.value.returncode is None
        # what the build printed before it was stopped is in the message, when it printed
        assert ("; the build's last lines:\npartial" in str(info.value)) is bool(expected)
        assert ("last lines" in str(info.value)) is bool(expected)

    def test_the_defaults_are_the_process_environment_and_the_zone_wrapper(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_lang_scip_java.invoke as invoke

        fake = _Fake()
        monkeypatch.setattr(invoke, "backend_index_scip_java", fake)
        monkeypatch.setattr("shutil.which", lambda n, **_: f"/opt/{n}")
        monkeypatch.setenv("HG_SCIP_JAVA_PROBE", "seen")
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        run_scip_java_index(_repo(tmp_path, "pom.xml"), scratch=scratch, log=print)
        assert fake.calls[0]["argv"][0] == "/opt/scip-java"
        assert fake.calls[0]["env"]["HG_SCIP_JAVA_PROBE"] == "seen"


_NAME = "scip-java"
_REFUSED = ScipJavaRefused


def _REPO_SETUP(repo: Path) -> None:
    (repo / "pom.xml").write_text("<project/>\n")


def _RUN(repo: Path, scratch: Path) -> bytes:
    scratch.mkdir()
    return run_scip_java_index(repo, scratch=scratch, log=lambda _m: None)


# The index run never starts a program the analysed repository supplies.
# Each arm puts a trap of the same name in the repository's ``bin`` and a
# fake that writes an index (and the PATH it was given) outside it.

def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.fixture
def _index_trap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    repo = tmp_path / "repo"
    marker = tmp_path / "marker"
    seen = tmp_path / "seen-path"
    _script(repo / "bin" / _NAME, f'echo "in-repo $0" >> {marker}\n')
    _script(tmp_path / "outside" / _NAME,
            f'printf "%s" "$PATH" > {seen}\nout=index.scip\n'
            'while [ $# -gt 0 ]; do [ "$1" = --output ] && out=$2; shift; done\n'
            'printf x > "$out"\n')
    _REPO_SETUP(repo)
    return {"repo": repo, "marker": marker, "seen": seen, "outside": tmp_path / "outside"}


def _child_path_entries(t: Dict[str, Path]) -> List[str]:
    return t["seen"].read_text().split(":")


class TestTheIndexRunNeverStartsTheRepositorysProgram:
    @pytest.mark.parametrize("relative", [True, False])
    def test_the_trap_is_real(self, _index_trap: Dict[str, Path],
                              monkeypatch: pytest.MonkeyPatch, relative: bool) -> None:
        """Control: a plain PATH lookup answers with the repository's program,
        and running it writes the marker."""
        t = _index_trap
        monkeypatch.chdir(t["repo"])
        entry = "bin" if relative else str(t["repo"] / "bin")
        found = shutil.which(_NAME, path=f"{entry}:{t['outside']}:/usr/bin:/bin")
        assert found is not None and Path(found).resolve() == (t["repo"] / "bin" / _NAME)
        subprocess.run([found], check=True)
        assert "in-repo" in t["marker"].read_text()

    @pytest.mark.parametrize("relative", [True, False])
    def test_a_path_entry_in_the_repository_is_passed_over(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch, relative: bool,
    ) -> None:
        """A relative entry (``bin``, read from the repository as cwd) and an
        absolute entry inside the repository: the run finds the program
        outside, and the program it starts gets neither entry."""
        t = _index_trap
        monkeypatch.chdir(t["repo"])
        entry = "bin" if relative else str(t["repo"] / "bin")
        monkeypatch.setenv("PATH", f"{entry}:{t['outside']}:/usr/bin:/bin")
        assert _RUN(t["repo"], t["repo"].parent / "scratch") == b"x"
        assert not t["marker"].exists()
        entries = _child_path_entries(t)
        assert entry not in entries and str(t["outside"]) in entries

    def test_a_link_into_the_repository_is_refused(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An entry outside holding a link to the repository's program: refused,
        and the reason says where it resolves."""
        t = _index_trap
        link = t["repo"].parent / "linked" / _NAME
        link.parent.mkdir()
        link.symlink_to(t["repo"] / "bin" / _NAME)
        monkeypatch.setenv("PATH", f"{link.parent}:/usr/bin:/bin")
        with pytest.raises(_REFUSED, match="inside the analysed repository"):
            _RUN(t["repo"], t["repo"].parent / "scratch")
        assert not t["marker"].exists()
