# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a type-checker backend's run ends, over every way it can (``backend_runner``)."""
# covers: packages/hypergumbo-core/src/hypergumbo_core/backend_runner.py
from __future__ import annotations

import contextlib
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, List, Optional, Tuple

import pytest
from google.protobuf.message import DecodeError

from hypergumbo_core import backend_runner
from hypergumbo_core.backend_runner import (
    BackendArm,
    IndexerError,
    IndexerFailed,
    IndexerMissing,
    IndexerRefused,
    IndexerWroteNothing,
    Log,
    NothingToBuild,
    NothingToIndex,
    find_program,
    repository_reader,
    run_backend,
    start_indexer,
    written_index,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    NO_CANDIDATE_FILES,
    PASS_CRASHED,
    UNREPORTED,
)
from hypergumbo_core.scip.sites import SiteTable


def _symbol(run_id: str) -> Symbol:
    return Symbol(
        id="go:a.go:1-1:F:function", name="F", kind="function", language="go", path="a.go",
        span=Span(start_line=1, end_line=1, start_col=0, end_col=1), origin_run_id=run_id)


def _index(_root: Path, _scratch: Path, _log: Log) -> bytes:
    return b"index"


def _translate(
    scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: SiteTable,
) -> Tuple[List[Symbol], List[Edge]]:
    return ([_symbol(run_id)] if scip_bytes else []), []


ARM = BackendArm(name="scip_go", index=_index, translate=_translate, has_sources=lambda _root: True)


def _yes(_name: str, _root: Path) -> bool:
    return True


def _raising(error: Exception) -> BackendArm:
    def index(_root: Path, _scratch: Path, _log: Log) -> bytes:
        raise error

    return replace(ARM, index=index)


class TestWhenItDoesNotRun:
    def test_turned_off(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "0")
        result = run_backend(_raising(AssertionError("ran")), tmp_path)
        assert (result.skipped, result.skip_reason, result.skip_reason_code) == (
            True, "scip-go backend not enabled", BACKEND_DISABLED)

    def test_on_and_not_there(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "1")
        monkeypatch.setattr("hypergumbo_core.scip_go_install.is_scip_go_available", lambda **_: False)
        monkeypatch.setattr("hypergumbo_core.scip_go_install.scip_go_unavailable_reason", lambda **_: "no 'scip-go'")
        result = run_backend(ARM, tmp_path)
        assert result.skip_reason == "scip-go backend on but not available: no 'scip-go'"
        assert result.skip_reason_code == BACKEND_DISABLED

    @pytest.mark.parametrize("error, code, steps", [
        (IndexerMissing("'scip-go' is not on PATH"), DEPENDENCY_UNAVAILABLE, True),
        (IndexerRefused("'go' resolves inside the analysed repository (x)"), DEPENDENCY_UNAVAILABLE, False),
        (NothingToBuild("no pom.xml"), DEPENDENCY_UNAVAILABLE, False),
        (IndexerFailed("exited 1", b"trace\nError: no go\n", returncode=1), PASS_CRASHED, False),
        (IndexerWroteNothing("exited 0 but wrote no index", b"Error: no go\n"), UNREPORTED, False),
        (IndexerError("something else"), PASS_CRASHED, False),
        (DecodeError("truncated"), PASS_CRASHED, False),
    ])
    def test_each_failure_keeps_its_code_and_says_what_helps(
        self, tmp_path: Path, error: Exception, code: str, steps: bool,
    ) -> None:
        warned: List[str] = []
        result = run_backend(_raising(error), tmp_path, gate=_yes, log=warned.append)
        assert (result.skipped, result.skip_reason_code) == (True, code)
        # The map keeps the bare message; the warning adds what the tool printed last.
        assert result.skip_reason == f"scip-go backend: {error}"
        assert len(warned) == 1 and warned[0].startswith(f"scip-go backend did not run on {tmp_path}: {error}")
        assert ("hypergumbo install-backend scip-go" in warned[0]) is steps
        assert ("no go" in warned[0]) is bool(getattr(error, "printed", b""))

    def test_an_index_the_translation_cannot_read_is_a_crash(self, tmp_path: Path) -> None:
        def translate(*_args: Any, **_options: Any) -> Any:
            raise DecodeError("truncated")

        result = run_backend(replace(ARM, translate=translate), tmp_path, gate=_yes, log=lambda _m: None)
        assert result.skip_reason_code == PASS_CRASHED

    def test_a_mistake_of_ours_is_not_swallowed(self, tmp_path: Path) -> None:
        with pytest.raises(ZeroDivisionError):
            run_backend(_raising(ZeroDivisionError()), tmp_path, gate=_yes)

    def test_without_a_log_it_warns(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning, match="did not run"):
            run_backend(_raising(IndexerMissing("gone")), tmp_path, gate=_yes)


class TestWhenItRuns:
    def test_every_record_names_the_run_and_the_scratch_directory_is_the_zone_s(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        prefixes: List[Optional[str]] = []
        given: List[Path] = []

        @contextlib.contextmanager
        def zone_dir(*, prefix: Optional[str] = None) -> Iterator[str]:
            prefixes.append(prefix)
            yield str(scratch)

        def index(root: Path, where: Path, log: Log) -> bytes:
            given.extend([root, where])
            log("one module of two was left out")
            return b"index"

        monkeypatch.setattr(backend_runner, "tmp_artifact_dir", zone_dir)
        warned: List[str] = []
        result = run_backend(replace(ARM, index=index), tmp_path, gate=_yes, log=warned.append)
        assert prefixes == ["hypergumbo-scip-go-"] and given == [tmp_path, scratch]
        assert not result.skipped and result.run is not None and result.run.pass_id == "scip_go"
        assert [s.origin_run_id for s in result.symbols] == [result.run.execution_id]
        assert warned == ["one module of two was left out"]
        assert result.run.warnings == ["UserWarning: one module of two was left out"]

    def test_what_it_says_at_each_place_travels_with_the_result(self, tmp_path: Path) -> None:
        def translate(
            scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: Any,
        ) -> Tuple[List[Symbol], List[Edge]]:
            sites["a.go"] = {}
            return [], []

        result = run_backend(replace(ARM, translate=translate), tmp_path, gate=_yes, log=lambda _m: None)
        assert result.site_references == {"a.go": {}}

    def test_no_symbol_in_a_repository_that_holds_its_files_is_worth_a_warning(self, tmp_path: Path) -> None:
        warned: List[str] = []
        arm = replace(ARM, index=lambda _r, _s, _l: b"")
        result = run_backend(arm, tmp_path, gate=_yes, log=warned.append)
        assert not result.skipped and result.run is not None and result.run.silence_reason == UNREPORTED
        assert warned == [f"scip-go backend produced no symbols for {tmp_path}, which holds Go files."]

    def test_no_symbol_where_there_is_nothing_to_read_is_not(self, tmp_path: Path) -> None:
        warned: List[str] = []
        arm = replace(ARM, index=lambda _r, _s, _l: b"", has_sources=lambda _r: False)
        result = run_backend(arm, tmp_path, gate=_yes, log=warned.append)
        assert result.run is not None and result.run.silence_reason != UNREPORTED and warned == []

    @pytest.mark.parametrize("has_sources, reason, recorded", [(False, NO_CANDIDATE_FILES, 0), (True, UNREPORTED, 1)])
    def test_nothing_to_index_warns_nobody_and_is_on_the_run_when_files_were_left(
        self, tmp_path: Path, has_sources: bool, reason: str, recorded: int,
    ) -> None:
        warned: List[str] = []
        arm = replace(_raising(NothingToIndex("no go.mod")), has_sources=lambda _r: has_sources)
        result = run_backend(arm, tmp_path, gate=_yes, log=warned.append)
        assert not result.skipped and result.run is not None and warned == []
        assert result.run.silence_reason == reason and len(result.run.warnings) == recorded

    @pytest.mark.parametrize("placed", [False, True])
    def test_a_supplied_index_is_read_and_nothing_is_started(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placed: bool,
    ) -> None:
        monkeypatch.setattr(backend_runner, "take_supplied_index", lambda *_a, **_k: b"given")
        read: List[bytes] = []

        def translate(scip_bytes: bytes, *_args: Any, **_options: Any) -> Tuple[List[Symbol], List[Edge]]:
            read.append(scip_bytes)
            return [], []

        arm = replace(
            _raising(AssertionError("started")), translate=translate, has_sources=lambda _r: False,
            place_supplied=(lambda scip_bytes, _root: b"placed " + scip_bytes) if placed else None)
        assert not run_backend(arm, tmp_path, gate=_yes).skipped
        assert read == [b"placed given" if placed else b"given"]


class TestTheReader:
    def test_it_reads_the_repository_and_nothing_else(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / "a").mkdir(parents=True)
        (repo / "a" / "b.go").write_text("package a\n")
        (tmp_path / "secret.txt").write_text("s")
        (repo / "link.go").symlink_to(tmp_path / "secret.txt")
        read = repository_reader(repo)
        assert read("a/b.go") == b"package a\n"
        for other in ("a/missing.go", "a", "../secret.txt", str(tmp_path / "secret.txt"), "link.go", "a\0b", ""):
            assert read(other) is None


class TestFindingTheProgram:
    def _which(self, answer: Optional[str]) -> Any:
        return lambda _name, **_options: answer

    def test_outside_the_repository(self, tmp_path: Path) -> None:
        tool = tmp_path / "bin" / "tool"
        tool.parent.mkdir()
        tool.write_text("")
        tool.chmod(0o755)
        (tmp_path / "repo").mkdir()
        assert Path(find_program("tool", tmp_path / "repo", {"PATH": str(tool.parent)})) == tool

    def test_nowhere(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
        with pytest.raises(IndexerMissing, match=r"^'tool' is not on PATH, and it is needed$"):
            find_program("tool", tmp_path, needed_because=", and it is needed")

    def test_a_copy_that_is_the_repository_s_own_is_refused(self, tmp_path: Path) -> None:
        own = tmp_path / "repo" / "tool"
        own.parent.mkdir()
        own.write_text("")
        own.chmod(0o755)
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "tool").symlink_to(own)
        with pytest.raises(IndexerRefused, match="inside"):
            find_program("tool", tmp_path / "repo", {"PATH": str(tmp_path / "bin")})


class TestTheLaunch:
    def test_what_the_launcher_is_given(self, tmp_path: Path) -> None:
        seen: dict = {}

        def launch(argv: List[str], **options: Any) -> str:
            seen.update(options, argv=argv)
            return "done"

        assert start_indexer(launch, ("t", "index"), what="t index", where=tmp_path, timeout_sec=5, cwd="/") == "done"
        assert seen == {"argv": ["t", "index"], "timeout": 5, "check": False, "cwd": "/"}

    @pytest.mark.parametrize("raised, printed", [
        (subprocess.TimeoutExpired("t", 5, stderr=b"working"), b"working"),
        (subprocess.TimeoutExpired("t", 5, output=b"merged"), b"merged"),
        (subprocess.TimeoutExpired("t", 5), b""),
    ])
    def test_out_of_time(self, tmp_path: Path, raised: Exception, printed: bytes) -> None:
        def launch(*_args: Any, **_options: Any) -> None:
            raise raised

        with pytest.raises(IndexerFailed, match="t index timed out after 5s on ") as failed:
            start_indexer(launch, ["t"], what="t index", where=tmp_path, timeout_sec=5)
        assert failed.value.printed == printed and failed.value.returncode is None

    def test_not_startable(self, tmp_path: Path) -> None:
        def launch(*_args: Any, **_options: Any) -> None:
            raise PermissionError("no")

        with pytest.raises(IndexerMissing, match="could not launch '/x/t': no"):
            start_indexer(launch, ["/x/t"], what="t index", where=tmp_path, timeout_sec=5)


class TestTheIndexItWrote:
    def _done(self, code: int, printed: Optional[bytes] = b"") -> Any:
        return SimpleNamespace(returncode=code, stderr=printed)

    def test_its_bytes(self, tmp_path: Path) -> None:
        (tmp_path / "i").write_bytes(b"index")
        assert written_index(self._done(0), tmp_path / "i", what="t index", where=tmp_path) == b"index"

    def test_none_at_exit_zero(self, tmp_path: Path) -> None:
        with pytest.raises(IndexerWroteNothing, match="t index exited 0 but wrote no ") as failed:
            written_index(self._done(0, b"said"), tmp_path / "i", what="t index", where=tmp_path)
        assert failed.value.printed == b"said"

    def test_a_failure_says_the_code_and_the_hint(self, tmp_path: Path) -> None:
        with pytest.raises(IndexerFailed, match=r"t index exited 3 on .*: no module$") as failed:
            written_index(self._done(3, None), tmp_path / "i", what="t index", where=tmp_path, hint=": no module")
        assert (failed.value.returncode, failed.value.printed) == (3, b"")

    def test_a_lack_of_memory_ends_the_run(self, tmp_path: Path) -> None:
        with pytest.raises(MemoryPressureError, match="scip-x"):
            written_index(self._done(-9), tmp_path / "i", what="scip-x index", where=tmp_path)
