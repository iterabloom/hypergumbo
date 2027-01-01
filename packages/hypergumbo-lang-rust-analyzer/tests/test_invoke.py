# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`hypergumbo_lang_rust_analyzer.invoke` (WI-duzul Slice B).

The module under test shells out to ``rust-analyzer scip`` — these
tests do **not** invoke the real binary. Every path is exercised
through the ``which`` and ``runner`` injection points so the test
suite is fast, hermetic, and portable. The "real binary" path is an
integration concern deferred to a separate gated test once the
analyzer-registry wiring lands.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_lang_rust_analyzer.invoke import (
    RustAnalyzerInvocationFailed,
    RustAnalyzerNoOutput,
    RustAnalyzerNotInstalled,
    RustAnalyzerRefused,
    run_rust_analyzer_scip,
)


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _which_missing(_name: str, **_: object) -> Optional[str]:
    return None


def _which_found(name: str, **_: object) -> str:
    return f"/fake/bin/{name}"


class TestResolveBinary:
    def test_missing_binary_raises_not_installed(self, tmp_path: Path) -> None:
        with pytest.raises(RustAnalyzerNotInstalled, match="rust-analyzer"):
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path, which=_which_missing,
            )

    def test_error_message_includes_requested_name(
        self, tmp_path: Path,
    ) -> None:
        with pytest.raises(RustAnalyzerNotInstalled, match="custom-bin"):
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                rust_analyzer_bin="custom-bin",
                which=_which_missing,
            )


class TestRunnerSuccess:
    def test_returns_scip_bytes_when_index_written(
        self, tmp_path: Path,
    ) -> None:
        scip_payload = b"\x00\x01fake-scip"
        (tmp_path / "index.scip").write_bytes(scip_payload)

        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            assert Path(cwd) == tmp_path
            assert cmd[1] == "scip"
            assert capture_output is True
            assert timeout == 600.0
            return _Completed()

        out = run_rust_analyzer_scip(
            tmp_path, cwd=tmp_path,
            which=_which_found, runner=_runner,
        )
        assert out == scip_payload

    def test_passes_workspace_as_third_arg(self, tmp_path: Path) -> None:
        workspace = tmp_path / "some" / "crate"
        workspace.mkdir(parents=True)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        (scratch / "index.scip").write_bytes(b"x")

        seen_cmd: list[str] = []

        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            seen_cmd.extend(cmd)
            return _Completed()

        run_rust_analyzer_scip(
            workspace, cwd=scratch,
            which=_which_found, runner=_runner,
        )
        assert seen_cmd[0] == "/fake/bin/rust-analyzer"
        assert seen_cmd[1] == "scip"
        assert seen_cmd[2] == str(workspace)

    def test_custom_timeout_forwarded(self, tmp_path: Path) -> None:
        (tmp_path / "index.scip").write_bytes(b"x")
        seen: dict[str, float] = {}

        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            seen["timeout"] = timeout
            return _Completed()

        run_rust_analyzer_scip(
            tmp_path, cwd=tmp_path,
            which=_which_found, runner=_runner, timeout_sec=42.5,
        )
        assert seen["timeout"] == 42.5


class TestRunnerFailures:
    def test_nonzero_exit_raises_invocation_failed(
        self, tmp_path: Path,
    ) -> None:
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            return _Completed(returncode=2, stderr=b"boom")

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert "exited 2" in str(excinfo.value)
        assert excinfo.value.stderr == b"boom"

    def test_timeout_raises_invocation_failed(self, tmp_path: Path) -> None:
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            raise subprocess.TimeoutExpired(
                cmd=cmd, timeout=timeout, stderr=b"stuck",
            )

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner, timeout_sec=5.0,
            )
        assert "timed out after 5.0s" in str(excinfo.value)
        assert excinfo.value.stderr == b"stuck"

    def test_a_launch_that_fails_after_the_probe_is_not_installed(self, tmp_path: Path) -> None:
        """Gone, not executable, a bad interpreter line: a named skip, not a crash."""
        def _runner(cmd, **_):
            raise FileNotFoundError(2, "No such file or directory", cmd[0])

        with pytest.raises(RustAnalyzerNotInstalled, match="could not launch") as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert "No such file or directory" in str(excinfo.value)

    def test_timeout_with_no_captured_stderr(self, tmp_path: Path) -> None:
        """TimeoutExpired may not carry stderr — exception still raises cleanly."""
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            raise subprocess.TimeoutExpired(
                cmd=cmd, timeout=timeout,
            )

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert excinfo.value.stderr == b""

    def test_success_exit_but_no_index_raises_no_output(
        self, tmp_path: Path,
    ) -> None:
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            return _Completed(stderr=b"metadata failed")

        with pytest.raises(RustAnalyzerNoOutput) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert "no index.scip" in str(excinfo.value)
        assert excinfo.value.stderr == b"metadata failed"

    def test_completed_without_stderr_handled(self, tmp_path: Path) -> None:
        """runner may return a CompletedProcess with stderr=None (defensive)."""
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            return _Completed(returncode=1, stderr=None)  # type: ignore[arg-type]

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert excinfo.value.stderr == b""

    def test_no_output_without_stderr_handled(self, tmp_path: Path) -> None:
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            return _Completed(stderr=None)  # type: ignore[arg-type]

        with pytest.raises(RustAnalyzerNoOutput) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert excinfo.value.stderr == b""


class TestInvocationFailedCarriesReturncode:
    """The degrade layer prints the exit code; a death for lack of memory ends the run."""

    def test_nonzero_exit_carries_returncode(self, tmp_path: Path) -> None:
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            return _Completed(returncode=101, stderr=b"panicked")

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert excinfo.value.returncode == 101

    @pytest.mark.parametrize(("code", "printed"), [
        (-9, b""), (137, b""), (134, b"memory allocation of 4294967296 bytes failed"),
    ])
    def test_out_of_memory_stops_the_run(self, tmp_path: Path, code: int, printed: bytes) -> None:
        with pytest.raises(MemoryPressureError, match="rust-analyzer"):
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path, which=_which_found,
                runner=lambda cmd, **_: _Completed(returncode=code, stderr=printed),
            )

    def test_timeout_sets_returncode_to_none(self, tmp_path: Path) -> None:
        """Timeout means we killed the process; no exit code to report."""
        def _runner(cmd, *, cwd, capture_output, timeout, **_):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout, stderr=b"")

        with pytest.raises(RustAnalyzerInvocationFailed) as excinfo:
            run_rust_analyzer_scip(
                tmp_path, cwd=tmp_path,
                which=_which_found, runner=_runner,
            )
        assert excinfo.value.returncode is None
        assert excinfo.value.stderr == b""


def test_with_no_runner_the_launch_goes_through_the_analyser_backend_zone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-tusos: the default launcher is the declared zone wrapper. This is the
    launch that executes the analysed project's build.rs, so it is the one a
    self-proof must not be blind to."""
    import hypergumbo_lang_rust_analyzer.invoke as invoke_mod

    (tmp_path / "index.scip").write_bytes(b"x")
    seen: list[list[str]] = []

    def wrapper(cmd, **kwargs):
        seen.append(cmd)
        return _Completed()

    monkeypatch.setattr(invoke_mod, "backend_index_rust_analyzer", wrapper)
    assert run_rust_analyzer_scip(tmp_path, cwd=tmp_path, which=_which_found) == b"x"
    assert seen and seen[0][1] == "scip"


_NAME = "rust-analyzer"
_REFUSED = RustAnalyzerRefused


def _REPO_SETUP(repo: Path) -> None:
    (repo / "Cargo.toml").write_text('[package]\nname = "r"\nversion = "0.1.0"\n')


def _RUN(repo: Path, scratch: Path) -> bytes:
    scratch.mkdir()
    return run_rust_analyzer_scip(repo, cwd=scratch)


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
