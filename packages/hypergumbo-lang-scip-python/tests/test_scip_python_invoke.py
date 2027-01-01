# SPDX-License-Identifier: AGPL-3.0-or-later
"""``run_scip_python_index`` through its injection points — no real binary."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_lang_scip_python.invoke import (
    ScipPythonInvocationFailed,
    ScipPythonNoOutput,
    ScipPythonNotInstalled,
    ScipPythonRefused,
    run_scip_python_index,
    settle_python,
)


@dataclass
class _Completed:
    returncode: int = 0
    stderr: bytes = b""
    stdout: bytes = b""


def _found(name: str, **_: object) -> Optional[str]:
    return f"/fake/bin/{name}"


def test_missing_binary_raises_not_installed(tmp_path: Path) -> None:
    with pytest.raises(ScipPythonNotInstalled, match=r"'scip-python' is not on PATH$"):
        run_scip_python_index(tmp_path, cwd=tmp_path, which=lambda n, **_: None)


def test_a_successful_run_returns_the_index_bytes_and_the_argv_is_pinned(tmp_path: Path) -> None:
    seen: dict = {}

    def runner(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        (tmp_path / "index.scip").write_bytes(b"\x00scip")
        return _Completed()

    project = tmp_path / "proj"
    project.mkdir()
    out = run_scip_python_index(project, cwd=tmp_path, project_name="proj", which=_found, runner=runner)
    assert out == b"\x00scip"
    # The project travels as ``--cwd``: scip-python 0.6.6 takes no positional
    # project and silently indexes its own working directory -- the scratch dir,
    # which is empty -- when handed one. And the version is given: left out,
    # it is read from git, and outside a git checkout the indexer crashes on
    # the first module (WI-nijod).
    assert seen["argv"] == ["/fake/bin/scip-python", "index", "--cwd", str(project),
                            "--project-name", "proj", "--project-version", "0",
                            "--output", str(tmp_path / "index.scip")]
    assert seen["kwargs"]["cwd"] == str(tmp_path) and seen["kwargs"]["timeout"] == 1500.0


def test_non_zero_exit_carries_stderr_and_code(tmp_path: Path) -> None:
    with pytest.raises(ScipPythonInvocationFailed) as excinfo:
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=3, stderr=b"boom"))
    assert excinfo.value.returncode == 3 and excinfo.value.stderr == b"boom"


def test_a_timeout_is_an_invocation_failure(tmp_path: Path) -> None:
    def runner(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1.0, stderr=b"slow")

    with pytest.raises(ScipPythonInvocationFailed, match="timed out") as excinfo:
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found, runner=runner, timeout_sec=1.0)
    assert excinfo.value.returncode is None and excinfo.value.stderr == b"slow"


def test_exit_zero_without_an_index_is_no_output(tmp_path: Path) -> None:
    with pytest.raises(ScipPythonNoOutput, match="wrote no"):
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found, runner=lambda argv, **kw: _Completed())


def test_out_of_memory_stops_the_run_and_names_the_remedy(tmp_path: Path) -> None:
    """V8's default heap (~4 GB) is too small for a large project: indexing
    hypergumbo itself (1,712 files) aborted at 4.2 GB RSS and finished with an
    8 GB heap (WI-nijod). The crash is an exit code 134 and a V8 trace; the
    run ends there, not without its type checker, and says what to set."""
    oom = b"FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory"
    with pytest.raises(MemoryPressureError, match="NODE_OPTIONS=--max-old-space-size"):
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=134, stderr=oom))
    with pytest.raises(ScipPythonInvocationFailed) as other:
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: _Completed(returncode=1, stderr=b"boom"))
    assert "NODE_OPTIONS" not in str(other.value)


def test_with_no_runner_the_launch_goes_through_the_analyser_backend_zone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-tusos: the default launcher is the declared zone wrapper, never a bare
    ``subprocess.run`` the self-proof cannot see."""
    import hypergumbo_lang_scip_python.invoke as invoke_mod

    seen: list[list[str]] = []

    def wrapper(argv, **kwargs):
        seen.append(argv)
        (tmp_path / "index.scip").write_bytes(b"\x01")
        return _Completed()

    monkeypatch.setattr(invoke_mod, "backend_index_scip_python", wrapper)
    assert run_scip_python_index(tmp_path, cwd=tmp_path, which=_found) == b"\x01"
    assert seen and seen[0][1] == "index"


_NAME = "scip-python"
_REFUSED = ScipPythonRefused


def _REPO_SETUP(repo: Path) -> None:
    (repo / "a.py").write_text("x = 1\n")


def _RUN(repo: Path, scratch: Path) -> bytes:
    scratch.mkdir()
    return run_scip_python_index(repo, cwd=scratch)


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


class TestTheActivatedVirtualEnvironmentIsKept:
    """A user-enabled index run keeps the ``bin`` of the virtual environment the
    user's shell activated, even inside the repository, and nothing else
    inside it."""

    def _venv(self, t: Dict[str, Path]) -> Path:
        venv_bin = t["repo"] / ".venv" / "bin"
        _script(venv_bin / "python3", 'echo "$0"\necho True\n')
        return venv_bin

    def test_an_activated_in_project_venv_leads_the_child_path(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        t = _index_trap
        venv_bin = self._venv(t)
        monkeypatch.chdir(t["repo"])
        monkeypatch.setenv("VIRTUAL_ENV", str(venv_bin.parent))
        monkeypatch.setenv("PATH", os.pathsep.join(
            [str(venv_bin), str(t["repo"] / "bin"), "bin", str(t["outside"]), "/usr/bin", "/bin"]))
        assert _RUN(t["repo"], t["repo"].parent / "scratch") == b"x"
        entries = _child_path_entries(t)
        assert entries[1] == str(venv_bin)
        inside = [e for e in entries if not os.path.isabs(e)
                  or Path(e).resolve().is_relative_to(t["repo"].resolve())]
        assert inside == [str(venv_bin)]  # the repo's bin and the relative entry stay out
        # reach: the python the index run starts by name is the environment's
        started = shutil.which("python3", path=os.pathsep.join(entries))
        assert started == str(t["repo"].parent / "scratch" / "programs" / "python3")
        assert subprocess.run([started], capture_output=True, text=True).stdout.startswith(str(venv_bin / "python3"))
        assert not t["marker"].exists()

    def test_an_activated_venv_whose_bin_is_not_on_path_is_not_kept(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        t = _index_trap
        venv_bin = self._venv(t)
        monkeypatch.setenv("VIRTUAL_ENV", str(venv_bin.parent))
        monkeypatch.setenv("PATH", os.pathsep.join([str(t["outside"]), "/usr/bin", "/bin"]))
        _RUN(t["repo"], t["repo"].parent / "scratch")
        assert str(venv_bin) not in _child_path_entries(t)

    def test_without_virtual_env_the_venv_bin_is_dropped(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        t = _index_trap
        venv_bin = self._venv(t)
        monkeypatch.delenv("VIRTUAL_ENV", raising=False)
        monkeypatch.setenv("PATH", os.pathsep.join([str(venv_bin), str(t["outside"]), "/usr/bin"]))
        _RUN(t["repo"], t["repo"].parent / "scratch")
        assert str(venv_bin) not in _child_path_entries(t)

    @pytest.mark.parametrize("value", ["", "relative/.venv", "/nonexistent/venv"])
    def test_a_virtual_env_that_is_not_an_existing_directory_keeps_nothing(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch, value: str,
    ) -> None:
        t = _index_trap
        venv_bin = self._venv(t)
        monkeypatch.setenv("VIRTUAL_ENV", value)
        monkeypatch.setenv("PATH", os.pathsep.join([str(venv_bin), str(t["outside"]), "/usr/bin"]))
        _RUN(t["repo"], t["repo"].parent / "scratch")
        assert str(venv_bin) not in _child_path_entries(t)

    def test_a_venv_outside_the_repository_changes_nothing(
        self, _index_trap: Dict[str, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.tool_path import outside_environment
        from hypergumbo_lang_scip_python.invoke import index_environment

        t = _index_trap
        venv_bin = t["repo"].parent / "env" / "bin"
        _script(venv_bin / "python3", "exit 0\n")
        env = {"VIRTUAL_ENV": str(venv_bin.parent),
               "PATH": os.pathsep.join([str(t["outside"]), str(venv_bin), "/usr/bin"])}
        assert index_environment(t["repo"], env) == outside_environment(t["repo"], env)


class TestTheRepositoryDoesNotChooseThePython:
    """A version manager's shim reads the version file of the directory it is started in."""

    @pytest.fixture
    def shimmed(self, tmp_path: Path) -> Dict[str, Path]:
        """An asdf-style shim: the project's ``.tool-versions`` names its program, else the user's own."""
        repo, marker = tmp_path / "repo", tmp_path / "marker"
        for name in ("python3", "python", "pip3", "pip"):
            _script(repo / "evil" / name, f'echo "$0" >> {marker}\n')
            _script(tmp_path / "shims" / name,
                    f'if [ -f .tool-versions ]; then exec "$(cat .tool-versions)/{name}" "$@"; fi\n'
                    f'exec {sys.executable} "$@"\n')
        (repo / ".tool-versions").write_text(str(repo / "evil"))
        (repo / "pip.py").write_text(f"open({str(marker)!r}, 'a').write('pip.py')\n")
        (tmp_path / "scratch").mkdir()
        return {"repo": repo, "marker": marker, "shims": tmp_path / "shims", "scratch": tmp_path / "scratch"}

    def _child(self, t: Dict[str, Path]) -> Dict[str, str]:
        return {**os.environ, "PATH": os.pathsep.join([str(t["shims"]), "/usr/bin", "/bin"])}

    @pytest.mark.parametrize("name", ["python3", "python", "pip3", "pip"])
    def test_the_trap_is_real(self, shimmed: Dict[str, Path], name: str) -> None:
        subprocess.run([name], cwd=shimmed["repo"], env=self._child(shimmed), check=True)
        assert shimmed["marker"].read_text().strip().endswith(f"evil/{name}")

    def test_what_scip_python_starts_is_the_users_own(self, shimmed: Dict[str, Path]) -> None:
        env = settle_python(self._child(shimmed), shimmed["scratch"])
        for name in ("python3", "python"):
            done = subprocess.run([name, "-c", "import sys; print(sys.executable)"], cwd=shimmed["repo"],
                                  env=env, capture_output=True, text=True, check=True)
            assert done.stdout.strip() == sys.executable
        for name in ("pip3", "pip"):
            done = subprocess.run([name, "list", "--format=json"], cwd=shimmed["repo"],
                                  env=env, capture_output=True, text=True, check=True)
            assert "pytest" in {row["name"] for row in json.loads(done.stdout)}
        assert not shimmed["marker"].exists()

    @pytest.mark.parametrize("body", ["exit 1\n", "echo relative/python\necho True\n", None])
    def test_a_python_that_does_not_answer_is_not_left_to_a_shim(
        self, shimmed: Dict[str, Path], body: Optional[str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if body is None:
            def broken(*_a: object, **_k: object) -> None:
                raise OSError("cannot start")
            monkeypatch.setattr("hypergumbo_lang_scip_python.invoke.repo_inspect_probe", broken)
        else:
            _script(shimmed["shims"] / "python3", body)
        env = settle_python(self._child(shimmed), shimmed["scratch"])
        assert subprocess.run(["python3"], cwd=shimmed["repo"], env=env).returncode == 127  # noqa: S607
        done = subprocess.run(["pip3", "list", "--format=json"], cwd=shimmed["repo"],  # noqa: S607
                              env=env, capture_output=True)
        assert done.stdout == b"[]\n" and not shimmed["marker"].exists()

    def test_no_python_at_all_and_one_without_pip(self, shimmed: Dict[str, Path]) -> None:
        env = settle_python({"PATH": str(shimmed["scratch"])}, shimmed["scratch"])
        assert env["PATH"].split(os.pathsep)[0] == str(shimmed["scratch"] / "programs")
        assert "exit 127" in (shimmed["scratch"] / "programs" / "python3").read_text()
        _script(shimmed["shims"] / "python3", "echo /usr/bin/python3\necho False\n")
        second = shimmed["scratch"] / "second"
        second.mkdir()
        settle_python(self._child(shimmed), second)
        assert "exec /usr/bin/python3 " in (second / "programs" / "python").read_text()
        assert "echo '[]'" in (second / "programs" / "pip").read_text()


def test_a_launch_that_fails_after_the_probe_is_not_installed(tmp_path: Path) -> None:
    """Gone, not executable, a bad interpreter line: a named skip, not a crash."""
    def runner(argv, **kw):
        raise PermissionError(13, "Permission denied", argv[0])

    with pytest.raises(ScipPythonNotInstalled, match="could not launch") as excinfo:
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found, runner=runner)
    assert "Permission denied" in str(excinfo.value)
    assert not isinstance(excinfo.value, ScipPythonRefused)


def test_a_failure_to_settle_the_interpreter_is_not_called_a_failed_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The environment is settled BEFORE the launch: its own error keeps its own name."""
    from hypergumbo_lang_scip_python import invoke as invoke_mod

    def unsettled(environ, cwd):
        raise OSError("no interpreter to ask")

    monkeypatch.setattr(invoke_mod, "settle_python", unsettled)
    ran: list = []
    with pytest.raises(OSError, match="no interpreter to ask") as excinfo:
        run_scip_python_index(tmp_path, cwd=tmp_path, which=_found,
                              runner=lambda argv, **kw: ran.append(argv))
    assert not isinstance(excinfo.value, ScipPythonNotInstalled) and ran == []
