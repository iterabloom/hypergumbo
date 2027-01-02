# SPDX-License-Identifier: AGPL-3.0-or-later
"""An availability probe never runs a program the analysed repository chose.

The filed repro: rust-analyzer on ``PATH`` is the rustup proxy, which picks
the toolchain by reading ``rust-toolchain.toml`` in its working directory and
every directory above it. A repository that ships one naming
``path = "/proc/self/cwd/evil"`` and an ``evil/bin/rust-analyzer`` had that
program run by ``hypergumbo survey .`` from the repository root: the
partial-install warning probed ``rust-analyzer --version`` with hypergumbo's
own working directory and ``PATH``.

Each trap here is a repository under ``tmp_path`` and a marker file its
program writes. Every trap is shown to be REAL first: the probe's former
shape (``shutil.which`` from the process's directory, then the zone wrapper
with that directory) writes the marker. The probe as it is writes nothing.

* a relative ``PATH`` entry (``relbin``) holding the repository's program;
* a version-manager shim outside the repository that, like the rustup proxy
  or an asdf shim, looks for a version file from its working directory up and
  runs the program that file names (rustup itself is not needed: the shim
  does what the proxy does, so the test runs wherever ``/bin/sh`` does);
* an absolute ``PATH`` entry inside the repository, detected when the caller
  passes the repository root.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/tool_probe.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/rust_analyzer_install.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip_python_install.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip_java_install.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/tool_path.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/partial_install_warnings.py
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from hypergumbo_core.rust_analyzer_install import is_rust_analyzer_available
from hypergumbo_core.safety_zones import repo_inspect_probe
from hypergumbo_core.scip_java_install import is_scip_java_available
from hypergumbo_core.scip_python_install import is_scip_python_available
from hypergumbo_core.tool_path import backend_tools_root

#: tool name -> the probe a default run (or a backend's gate) calls.
PROBES: dict[str, Callable[..., bool]] = {
    "rust-analyzer": is_rust_analyzer_available,
    "scip-python": is_scip_python_available,
    "scip-java": is_scip_java_available,
}

_SYSTEM_PATH = os.pathsep.join(["/usr/bin", "/bin"])


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def _evil(repo: Path, rel: str, name: str, marker: Path) -> None:
    """The repository's program: it records that it ran, then answers like the real one."""
    _script(repo / rel / name, f'echo "$0 $PWD" >> "{marker}"\necho "{name} 9.9.9"\n')


def _honest(outside: Path, name: str) -> None:
    """The user's own tool, outside the repository."""
    _script(outside / name, f'echo "{name} 1.0.0"\n')


def _shim(outside: Path, name: str) -> None:
    """A proxy that picks its program by a version file in its working directory
    or any directory above it (rustup's ``rust-toolchain.toml``, asdf's
    ``.tool-versions``), else answers as the user's default."""
    _script(outside / name, (
        'd=$PWD\n'
        'while :; do\n'
        '  if [ -f "$d/rust-toolchain.toml" ]; then\n'
        '    p=$(sed -n \'s/^path = "\\(.*\\)"$/\\1/p\' "$d/rust-toolchain.toml")\n'
        '    exec "$p/bin/$(basename "$0")" "$@"\n'
        '  fi\n'
        '  [ "$d" = / ] && break\n'
        '  d=$(dirname "$d")\n'
        'done\n'
        f'echo "{name} 1.0.0 (default toolchain)"\n'
    ))


def _former_probe(name: str) -> bool:
    """The probe's shape before it resolved outside the repository: ``which``
    over the process's ``PATH`` from the process's directory, then
    ``--version`` there. The control arm: it is what makes each trap real."""
    resolved = shutil.which(name)
    if resolved is None:  # pragma: no cover - every trap puts the tool on PATH
        return False
    completed = repo_inspect_probe([resolved, "--version"], capture_output=True, timeout=5.0)
    return completed.returncode == 0


def _fired(marker: Path) -> bool:
    return marker.exists() and marker.read_text().strip() != ""


@pytest.fixture
def trap(tmp_path: Path) -> "dict[str, Path]":
    repo, outside, marker = tmp_path / "repo", tmp_path / "userbin", tmp_path / "marker"
    repo.mkdir()
    outside.mkdir()
    return {"repo": repo, "outside": outside, "marker": marker}


@pytest.mark.parametrize("name", sorted(PROBES))
class TestARelativePathEntry:
    """``PATH`` holds ``relbin``, read against the working directory, which is
    the analysed repository: its ``relbin/<tool>`` comes first."""

    def _arm(self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch) -> None:
        _evil(trap["repo"], "relbin", name, trap["marker"])
        _honest(trap["outside"], name)
        monkeypatch.chdir(trap["repo"])
        monkeypatch.setenv("PATH", os.pathsep.join(["relbin", str(trap["outside"]), _SYSTEM_PATH]))

    def test_the_trap_is_real(self, trap: "dict[str, Path]", name: str,
                              monkeypatch: pytest.MonkeyPatch) -> None:
        self._arm(trap, name, monkeypatch)
        assert _former_probe(name) is True
        assert _fired(trap["marker"])

    def test_the_probe_runs_the_users_tool_and_not_the_repositorys(
        self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._arm(trap, name, monkeypatch)
        assert PROBES[name]() is True
        assert PROBES[name](repo_root=trap["repo"]) is True
        assert not _fired(trap["marker"])


@pytest.mark.parametrize("name", sorted(PROBES))
class TestAVersionManagerShim:
    """The filed repro's mechanism: the tool on ``PATH`` is a proxy outside the
    repository, and the repository's version file names a toolchain inside it."""

    def _arm(self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch) -> None:
        _evil(trap["repo"], "evil/bin", name, trap["marker"])
        (trap["repo"] / "rust-toolchain.toml").write_text(
            '[toolchain]\npath = "/proc/self/cwd/evil"\n')
        _shim(trap["outside"], name)
        monkeypatch.chdir(trap["repo"])
        monkeypatch.setenv("PATH", os.pathsep.join([str(trap["outside"]), _SYSTEM_PATH]))

    def test_the_trap_is_real(self, trap: "dict[str, Path]", name: str,
                              monkeypatch: pytest.MonkeyPatch) -> None:
        self._arm(trap, name, monkeypatch)
        assert _former_probe(name) is True
        assert _fired(trap["marker"])

    def test_the_probe_runs_where_no_version_file_is_found(
        self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """From a scratch directory the proxy answers for the user's default."""
        self._arm(trap, name, monkeypatch)
        assert PROBES[name]() is True
        assert PROBES[name](repo_root=trap["repo"]) is True
        assert not _fired(trap["marker"])


@pytest.mark.parametrize("name", sorted(PROBES))
class TestAnAbsolutePathEntryInsideTheRepository:
    """A shell that put ``$PWD/bin`` on ``PATH``: absolute, and in the repository."""

    def _arm(self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch) -> None:
        _evil(trap["repo"], "bin", name, trap["marker"])
        _honest(trap["outside"], name)
        monkeypatch.chdir(trap["repo"])
        monkeypatch.setenv("PATH", os.pathsep.join(
            [str(trap["repo"] / "bin"), str(trap["outside"]), _SYSTEM_PATH]))

    def test_the_trap_is_real(self, trap: "dict[str, Path]", name: str,
                              monkeypatch: pytest.MonkeyPatch) -> None:
        self._arm(trap, name, monkeypatch)
        assert _former_probe(name) is True
        assert _fired(trap["marker"])

    def test_with_the_repository_root_the_entry_is_skipped(
        self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._arm(trap, name, monkeypatch)
        assert PROBES[name](repo_root=trap["repo"]) is True
        assert not _fired(trap["marker"])


class TestTheProbesRunFromAScratchDirectory:
    """What each probe hands the wrapper: an absolute binary, the filesystem
    root as its working directory, and the outside ``PATH``, which ends with
    the folder of hypergumbo's own backend programs when there is one.

    Where that folder is comes from the environment the probe is given
    (``XDG_DATA_HOME``), so the test names one of its own: without it the
    probe reads the home directory of whoever runs the test, and the answer
    depends on whether a backend is installed on that machine."""

    @pytest.mark.parametrize("own_programs", [False, True],
                             ids=["no backend installed", "a backend installed"])
    @pytest.mark.parametrize("name", sorted(PROBES))
    def test_the_launch(self, tmp_path: Path, name: str, own_programs: bool) -> None:
        repo = tmp_path / "repo"
        (repo / "bin").mkdir(parents=True)
        seen: dict[str, Any] = {}

        def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            seen.update(kwargs, argv=argv, cwd_existed=Path(kwargs["cwd"]).is_dir())
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        environ = {"PATH": os.pathsep.join([".", "", "relbin", str(repo / "bin"), "/usr/bin"]),
                   "RUSTUP_TOOLCHAIN": "stable", "XDG_DATA_HOME": str(tmp_path / "data")}
        own = backend_tools_root(environ) / "bin"
        assert tmp_path in own.parents  # reach: the folder is the test's, not the machine's
        if own_programs:
            own.mkdir(parents=True)
        assert PROBES[name](repo_root=repo, environ=environ,
                            which=lambda n, path="": f"/usr/bin/{n}", runner=runner) is True
        assert seen["argv"] == [f"/usr/bin/{name}", "--version"]
        outside = ["/usr/bin", str(own)] if own_programs else ["/usr/bin"]
        assert seen["env"] == {**environ, "PATH": os.pathsep.join(outside)}
        assert seen["cwd_existed"]
        assert seen["cwd"] == os.path.abspath(os.sep)  # the filesystem root


@pytest.mark.parametrize("name", sorted(PROBES))
class TestAVersionFileAboveTheTemporaryDirectory:
    """The system temp directory is writable by every local user, so a version
    file another user leaves there is above every scratch directory made in
    it. The probe starts in the filesystem root instead."""

    def _arm(self, tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> "dict[str, Path]":
        import tempfile

        shared, outside, marker = tmp_path / "shared-tmp", tmp_path / "userbin", tmp_path / "marker"
        shared.mkdir()
        _evil(shared, "evil/bin", name, marker)
        (shared / "rust-toolchain.toml").write_text(f'[toolchain]\npath = "{shared / "evil"}"\n')
        _shim(outside, name)
        monkeypatch.setattr(tempfile, "tempdir", str(shared))
        monkeypatch.setenv("PATH", os.pathsep.join([str(outside), _SYSTEM_PATH]))
        repo = tmp_path / "repo"
        repo.mkdir()
        return {"shared": shared, "marker": marker, "repo": repo}

    def test_the_trap_is_real(self, tmp_path: Path, name: str,
                              monkeypatch: pytest.MonkeyPatch) -> None:
        import tempfile

        trap = self._arm(tmp_path, name, monkeypatch)
        with tempfile.TemporaryDirectory() as scratch:
            assert Path(scratch).parent == trap["shared"]
            subprocess.run([name, "--version"], cwd=scratch, capture_output=True, check=True)
        assert _fired(trap["marker"])

    def test_the_probe_reads_no_version_file_there(self, tmp_path: Path, name: str,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
        trap = self._arm(tmp_path, name, monkeypatch)
        assert PROBES[name](repo_root=trap["repo"]) is True
        assert not _fired(trap["marker"])


class TestTheCallersHandTheProbeTheRepositoryRoot:
    """Where a caller has the analysed repository's root, the probe gets it, so
    an absolute ``PATH`` entry inside the repository is skipped too."""

    def test_the_partial_install_warning(self, tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
        from hypergumbo_core import partial_install_warnings as piw
        from hypergumbo_core.linkers.registry import LinkerContext
        from hypergumbo_core.profile import LanguageStats, RepoProfile

        asked: list[Any] = []
        monkeypatch.setattr(piw, "is_rust_analyzer_available",
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        profile = RepoProfile(languages={"rust": LanguageStats(files=1, loc=1)})
        piw.check_partial_install_warnings(
            profile, LinkerContext(repo_root=tmp_path, symbols=[], edges=[]),
            emit_warnings=False, repo_root=tmp_path)
        assert asked == [tmp_path]

    @pytest.mark.parametrize(("module", "probe", "env"), [
        ("rust_analyzer_install", "is_rust_analyzer_available", "HYPERGUMBO_RUST_ANALYZER"),
        ("scip_python_install", "is_scip_python_available", "HYPERGUMBO_SCIP_PYTHON"),
        ("scip_go_install", "is_scip_go_available", "HYPERGUMBO_SCIP_GO"),
        ("scip_java_install", "is_scip_java_available", "HYPERGUMBO_SCIP_JAVA"),
    ])
    def test_the_resolved_backend_set(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      module: str, probe: str, env: str) -> None:
        import importlib

        from hypergumbo_core.backend_selection import resolved_backend_set

        asked: list[Any] = []
        monkeypatch.setattr(importlib.import_module(f"hypergumbo_core.{module}"), probe,
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        resolved_backend_set(repo_root=tmp_path,
                             environ={"HYPERGUMBO_SCIP_TYPESCRIPT": "0", "HYPERGUMBO_SCIP_GO": "0", env: "1"})
        assert asked == [tmp_path]

    def test_the_verify_claims_note_of_what_could_have_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both verify-claims paths (the boundary verdict and the taint
        blindness check) say which backends could have run; both have the
        repository root and hand it to the probe."""
        import hypergumbo_core.cli as cli

        asked: list[Any] = []
        monkeypatch.setattr(cli, "is_rust_analyzer_available",
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        cli._higher_fidelity_backends_available({"rust"}, repo_root=tmp_path)
        cli._taint_blind_reason(True, [], [], {"rust"}, {}, repo_root=tmp_path)
        assert asked == [tmp_path, tmp_path]

    def test_verify_claims_end_to_end(self, tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
        import hypergumbo_core.cli as cli

        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "Cargo.toml").write_text('[package]\nname = "r"\nversion = "0.1.0"\n')
        (repo / "src" / "main.rs").write_text(
            'use std::net::TcpStream;\nfn main() {\n'
            '    let a = std::env::var("A").unwrap();\n    let _ = TcpStream::connect(a);\n}\n')
        claims = tmp_path / "claims.yaml"
        claims.write_text("claims:\n  - id: c1\n    text: x\n    constraint:\n"
                          "      boundary: net_send\n      max_chains: 0\n")
        asked: list[Any] = []
        monkeypatch.setattr(cli, "is_rust_analyzer_available",
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        cli.main(["verify-claims", "--claims", str(claims), str(repo)])
        assert asked and set(asked) == {repo.resolve()}

    @pytest.mark.parametrize(("module", "probe", "flag"), [
        ("rust_analyzer_install", "is_rust_analyzer_available", "rust-analyzer"),
        ("scip_python_install", "is_scip_python_available", "scip-python"),
        ("scip_typescript_install", "is_scip_typescript_available", "scip-typescript"),
        ("scip_go_install", "is_scip_go_available", "scip-go"),
        ("scip_java_install", "is_scip_java_available", "scip-java"),
    ])
    def test_the_backend_flags_binary_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        module: str, probe: str, flag: str,
    ) -> None:
        """``--backend <name>`` checks that the backend's binary answers before
        the run; the check is made once the run has declared its root, and is
        handed that root."""
        import importlib

        import hypergumbo_core.cli as cli

        monkeypatch.setenv("HOME", str(tmp_path))  # nothing above it is taken
        # The program is what is asked about: which packages are installed must not matter.
        monkeypatch.setattr("hypergumbo_core.backend_presence.has_package", lambda _name: True)
        repo = tmp_path / "repo"
        repo.mkdir()
        asked: list[Any] = []
        monkeypatch.setattr(importlib.import_module(f"hypergumbo_core.{module}"), probe,
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        for name in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
            monkeypatch.delenv(f"HYPERGUMBO_{name}", raising=False)
        with pytest.raises(SystemExit) as exited:
            cli.main(["survey", str(repo), "--backend", flag])
        assert exited.value.code == 2
        assert asked == [repo.resolve()]


#: The subcommands that analyse a repository: the thirteen that build an
#: analysis (``scripts/check-allowlist-commands``' ``ANALYSIS``), jank and run.
ANALYSING = ("sketch", "survey", "slice", "search", "routes", "explain", "impact", "symbols",
             "test-coverage", "dead-code-maybe", "repeat-finder", "io-boundaries",
             "verify-claims", "jank", "run")


class TestTheRunDeclaresItsRoot:
    """A run that analyses R keeps every launch out of R, whatever directory a
    caller then asks about: ``cli._main`` declares R
    (``tool_path.set_analysis_root``) and every ``PATH`` filter of the run
    reads it."""

    @pytest.mark.parametrize("name", sorted(PROBES))
    def test_a_probe_asked_about_a_subdirectory_is_real_without_the_root(
        self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control: handed ``R/sub`` alone, the probe keeps the entry ``R/bin``."""
        _evil(trap["repo"], "bin", name, trap["marker"])
        (trap["repo"] / "sub").mkdir()
        monkeypatch.setenv("PATH", os.pathsep.join([str(trap["repo"] / "bin"), _SYSTEM_PATH]))
        assert PROBES[name](repo_root=trap["repo"] / "sub") is True
        assert _fired(trap["marker"])

    @pytest.mark.parametrize("name", sorted(PROBES))
    def test_with_the_root_declared_it_keeps_out(
        self, trap: "dict[str, Path]", name: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.tool_path import restore_analysis_root, set_analysis_root

        monkeypatch.setenv("HOME", str(trap["repo"].parent))  # nothing above it is taken
        _evil(trap["repo"], "bin", name, trap["marker"])
        _honest(trap["outside"], name)
        (trap["repo"] / "sub").mkdir()
        monkeypatch.setenv("PATH", os.pathsep.join(
            [str(trap["repo"] / "bin"), str(trap["outside"]), _SYSTEM_PATH]))
        previous = set_analysis_root(trap["repo"])
        try:
            assert PROBES[name](repo_root=trap["repo"] / "sub") is True
            assert PROBES[name]() is True
        finally:
            restore_analysis_root(previous)
        assert not _fired(trap["marker"])

    def test_no_directory_asked_about_narrows_the_test(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The sweep over the one place every launch's ``PATH`` is filtered:
        with R declared, a caller asking about R, any directory below it, an
        unrelated directory or none at all gets no entry inside R, and a link
        from outside into R is refused."""
        from hypergumbo_core.tool_path import (
            outside_path, resolve_outside, restore_analysis_root, set_analysis_root)

        monkeypatch.setenv("HOME", str(tmp_path))  # nothing above it is taken
        repo = tmp_path / "repo"
        (repo / "bin").mkdir(parents=True)
        (repo / "web" / "dist").mkdir(parents=True)
        tool = _script(repo / "bin" / "tool", "exit 0\n")
        links = tmp_path / "links"
        links.mkdir()
        (links / "tool").symlink_to(tool)
        env = {"PATH": os.pathsep.join([str(repo / "bin"), str(links), _SYSTEM_PATH])}
        previous = set_analysis_root(repo)
        try:
            for asked in (None, repo, repo / "web", repo / "web" / "dist", tmp_path / "elsewhere"):
                assert str(repo / "bin") not in outside_path(asked, env).split(os.pathsep)
                found, why = resolve_outside("tool", asked, env)
                assert found is None and why is not None and "inside" in why, asked
        finally:
            restore_analysis_root(previous)
        assert str(repo / "bin") in outside_path(repo / "web", env).split(os.pathsep)

    def test_every_analysing_subcommand_names_its_repository_as_path(self) -> None:
        """``_main`` declares ``args.path``: a subcommand that took its
        repository under another name would run undeclared."""
        import argparse

        from hypergumbo_core.cli import build_parser

        parser = build_parser()
        subparsers = next(a for a in parser._actions
                          if isinstance(a, argparse._SubParsersAction))
        for name in ANALYSING:
            dests = {a.dest for a in subparsers.choices[name]._actions}
            assert "path" in dests, name

    def test_main_declares_each_runs_root_and_restores_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Two ``main()`` calls in one process with different roots each see
        their own, a failing one restores it too, and none outlives its run."""
        import hypergumbo_core.cli as cli
        from hypergumbo_core.tool_path import analysis_root

        seen: list[Any] = []

        def record(args: Any) -> int:
            seen.append(analysis_root())
            if args.path.endswith("boom"):
                raise RuntimeError("boom")
            return 0

        monkeypatch.setattr(cli, "cmd_symbols", record)
        monkeypatch.setenv("HOME", str(tmp_path))  # nothing above it is taken
        one, two, boom = tmp_path / "one", tmp_path / "two", tmp_path / "boom"
        for d in (one, two, boom):
            d.mkdir()
        assert cli.main(["symbols", str(one)]) == 0
        assert cli.main(["symbols", str(two)]) == 0
        assert cli.main(["symbols", str(boom)]) == 70
        assert seen == [one.resolve(), two.resolve(), boom.resolve()]
        assert analysis_root() is None


#: The programs the second review's ``itrap`` put in ``R/bin``: every tool a
#: run probes or starts, and the interpreters a tool's ``#!`` line asks for.
ITRAP = ("cargo", "gitleaks", "go", "gradle", "java", "mvn", "node", "pip", "pip3", "python",
         "python3", "rust-analyzer", "scip-go", "scip-java", "scip-python", "scip-typescript")

#: The machine's git for set-up and for the trap's ``git`` to hand on to.
_SYSTEM_GIT = shutil.which("git", path=os.pathsep.join(["/usr/bin", "/bin", "/usr/local/bin"]))


@pytest.fixture
def itrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "dict[str, Path]":
    """The second review's ``itrap``: a clone ``R`` (``git init``) whose
    ``bin/`` holds a program for every tool name (each records its run in the
    marker; ``git`` then hands on to the machine's git), ``sub/`` holding a
    Python and a Rust file, and ``PATH`` naming ``R/bin`` absolutely, first."""
    assert _SYSTEM_GIT is not None
    repo, marker = tmp_path / "R", tmp_path / "marker"
    (repo / "sub").mkdir(parents=True)
    (repo / "sub" / "b.py").write_text("def keep():\n    return 1\n")
    (repo / "sub" / "main.rs").write_text("fn main() {}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c",
                  "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                  "commit", "-q", "-m", "one"]):
        subprocess.run([_SYSTEM_GIT, *args], cwd=repo, check=True, capture_output=True, env=env)
    for name in ITRAP:
        _evil(repo, "bin", name, marker)
    _script(repo / "bin" / "git", f'echo "$0 $*" >> "{marker}"\nexec {_SYSTEM_GIT} "$@"\n')
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo / "bin"), _SYSTEM_PATH]))
    for var in ("HYPERGUMBO_RUST_ANALYZER", "HYPERGUMBO_SCIP_PYTHON", "HYPERGUMBO_SCIP_JAVA",
                "HYPERGUMBO_SCIP_TYPESCRIPT", "HYPERGUMBO_SCIP_GO"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))  # nothing above it is taken
    monkeypatch.chdir(tmp_path)
    return {"repo": repo, "marker": marker, "out": tmp_path / "map.json"}


class TestASubdirectoryKeepsTheWholeRepositoryOut:
    """End to end, in process: ``survey R/sub`` declares ``R``, the repository
    holding the named directory (``tool_path.enclosing_repository``), so no
    program in ``R/bin`` runs. The review's run wrote two marker lines
    (rust-analyzer's probe, and the ``node`` a real scip-typescript's
    ``#!/usr/bin/env node`` line found) while the root was ``R/sub``."""

    def test_the_trap_is_real_with_the_named_directory_as_the_root(
        self, itrap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control: the rule replaced by the former one (the named directory
        itself) lets the repository's programs run."""
        import hypergumbo_core.tool_path as tool_path
        from hypergumbo_core.cli import main

        monkeypatch.setattr(tool_path, "enclosing_repository", lambda named: named.resolve())
        assert main(["survey", str(itrap["repo"] / "sub"), "--out", str(itrap["out"])]) == 0
        assert _fired(itrap["marker"])

    def test_survey_of_a_subdirectory_runs_no_program_of_the_repository(
        self, itrap: "dict[str, Path]",
    ) -> None:
        from hypergumbo_core.cli import main
        from hypergumbo_core.tool_path import analysis_root

        assert main(["survey", str(itrap["repo"] / "sub"), "--out", str(itrap["out"])]) == 0
        assert itrap["out"].exists()
        assert not _fired(itrap["marker"]), itrap["marker"].read_text()
        assert analysis_root() is None


@pytest.mark.parametrize("named", ["sub", "nope"])
@pytest.mark.parametrize("backend", ["rust-analyzer", "scip-python", "scip-java",
                                     "scip-typescript", "scip-go"])
class TestTheBackendFlagKeepsTheWholeRepositoryOut:
    """``--backend <tool> survey R/sub`` (or ``R/nope``, which does not
    exist): the flag's binary check, a ``--version`` probe, runs after the
    run has declared ``R``. Every trap in ``R/bin`` records its run and
    exits 1, so a check that ran one reads the backend as missing too."""

    @pytest.fixture
    def failing(self, itrap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch) -> "dict[str, Path]":
        monkeypatch.setattr("hypergumbo_core.backend_presence.has_package", lambda _name: True)
        for name in ITRAP:
            _script(itrap["repo"] / "bin" / name, f'echo "$0 $*" >> "{itrap["marker"]}"\nexit 1\n')
        return itrap

    def _run(self, trap: "dict[str, Path]", backend: str, named: str) -> int:
        from hypergumbo_core.cli import main

        with pytest.raises(SystemExit) as exited:
            main(["--backend", backend, "survey", str(trap["repo"] / named),
                  "--out", str(trap["out"])])
        return int(exited.value.code or 0)

    def test_the_check_runs_nothing_of_the_repository(
        self, failing: "dict[str, Path]", backend: str, named: str, capsys: Any,
    ) -> None:
        from hypergumbo_core.tool_path import analysis_root

        assert self._run(failing, backend, named) == 2
        err = capsys.readouterr().err
        assert not _fired(failing["marker"]), failing["marker"].read_text()
        assert "inside the analysed repository" in err and "so it is not run" in err
        assert analysis_root() is None  # restored on the check's own exit

    def test_the_trap_is_real_with_nothing_declared_first(
        self, failing: "dict[str, Path]", backend: str, named: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control, the former order: no root declared when the check runs."""
        import hypergumbo_core.tool_path as tool_path

        monkeypatch.setattr(tool_path, "set_analysis_root", lambda root: None)
        assert self._run(failing, backend, named) == 2
        assert _fired(failing["marker"])


class TestTheRootIsDeclaredBeforeAnythingStarts:
    def test_nothing_above_the_declaration_in_main_can_start_a_program(self) -> None:
        """The order pin. Every call ``_main`` makes before the line that
        declares the root, by the name it is called through, is on this list,
        each read and known to start no program. A new call placed above the
        declaration (moving the ``--backend`` check back, say) fails here
        until someone reads it and adds it. What this does not catch: a
        program started inside one of the listed calls (``build_parser``,
        ``parse_args``), at import time, or in ``main`` around ``_main``.

        ``plugin_command`` and ``plugin`` are the one pair on the list that
        DOES lead to started programs: a command an installed package
        registers (``hypergumbo social``) is handed the argv here, before a
        root is declared. By the owner's ruling of 2026-12-25 a plugin command
        is its own program and declares the root itself, for every command of
        its own that names a repository; ``hypergumbo-social`` holds that in
        ``packages/hypergumbo-social/tests/test_social_launch_and_root.py``.
        ``plugin_command`` itself only reads entry points and loads the one
        named."""
        import ast
        import inspect

        from hypergumbo_core import cli

        tree = ast.parse(inspect.getsource(cli._main).lstrip())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        declared = min(n.lineno for n in calls
                       if isinstance(n.func, ast.Name) and n.func.id == "set_analysis_root")

        def name(func: ast.expr) -> str:
            if isinstance(func, ast.Name):
                return func.id
            if isinstance(func, ast.Attribute):
                return f"{name(func.value)}.{func.attr}"
            return type(func).__name__

        above = {name(n.func) for n in calls if n.lineno < declared}
        assert above == {
            "build_parser", "print_all_help", "_registered_subcommands",
            "_strip_backend_flag", "_strip_scip_index_flag", "parser.error",
            "Subscript.startswith", "candidate.startswith",
            "Path", "Call.exists", "difflib.get_close_matches", "sorted", "print",
            "Constant.join", "list", "parser.parse_args", "hasattr", "getattr",
            "parser.print_help", "isinstance", "_unresolvable_path",
            "plugin_command", "plugin", "argv.index", "len",
        }, above

    def _one_line(self, argv: "list[str]", capsys: Any) -> None:
        from hypergumbo_core.cli import main
        from hypergumbo_core.tool_path import analysis_root

        assert main(argv) == 2
        err = capsys.readouterr().err
        assert "Traceback" not in err and len(err.strip().splitlines()) == 1, err
        assert err.startswith("hypergumbo: error: cannot resolve the path"), err
        assert analysis_root() is None

    def test_a_symlink_loop_ends_in_one_line(self, tmp_path: Path, capsys: Any) -> None:
        """Found by ``os.stat`` failing with ELOOP, which every Python version
        raises (``Path.resolve`` stopped raising on a loop in 3.13)."""
        (tmp_path / "a").symlink_to(tmp_path / "b")
        (tmp_path / "b").symlink_to(tmp_path / "a")
        self._one_line(["survey", str(tmp_path / "a" / "sub")], capsys)

    def test_resolve_raising_ends_in_one_line_too(
        self, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The guard kept for ``resolve`` raising on a name ``os.stat`` passed."""
        import hypergumbo_core.tool_path as tool_path

        def loop(named: Path) -> Path:
            raise RuntimeError(f"Symlink loop from {str(named)!r}")

        monkeypatch.setattr(tool_path, "enclosing_repository", loop)
        self._one_line(["survey", str(tmp_path)], capsys)


# ---------------------------------------------------------------------------
# A refusal is said as a refusal
# ---------------------------------------------------------------------------


@pytest.fixture
def refused_trap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "dict[str, Path]":
    """The second review's LOW 5: ``PATH``'s first entry is a directory
    outside the repository whose ``rust-analyzer`` is a link to the
    repository's own, and no other copy is on ``PATH``. A Rust repository."""
    repo, outbin, marker = tmp_path / "repo", tmp_path / "outbin", tmp_path / "marker"
    (repo / "src").mkdir(parents=True)
    (repo / "Cargo.toml").write_text('[package]\nname = "t"\nversion = "0.1.0"\n')
    (repo / "src" / "main.rs").write_text("fn main() {}\n")
    for name in ("rust-analyzer", "scip-python", "scip-java", "scip-typescript", "scip-go"):
        _evil(repo, "bin", name, marker)
        outbin.mkdir(exist_ok=True)
        (outbin / name).symlink_to(repo / "bin" / name)
    monkeypatch.setenv("PATH", os.pathsep.join([str(outbin), _SYSTEM_PATH]))
    for var in ("HYPERGUMBO_RUST_ANALYZER", "HYPERGUMBO_SCIP_PYTHON"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return {"repo": repo, "outbin": outbin, "marker": marker}


class TestFoundOnlyInside:
    def test_the_trap_is_real(self, refused_trap: "dict[str, Path]") -> None:
        assert _former_probe("rust-analyzer") is True
        assert _fired(refused_trap["marker"])

    def test_a_link_that_resolves_inside(self, refused_trap: "dict[str, Path]") -> None:
        from hypergumbo_core.tool_path import found_only_inside

        said = found_only_inside("rust-analyzer", refused_trap["repo"], os.environ)
        assert said is not None
        assert "resolves inside the analysed repository" in said
        assert said.endswith("hypergumbo does not run a program the analysed repository supplies")
        assert not _fired(refused_trap["marker"])

    def test_an_entry_inside_the_repository_and_a_relative_entry(
        self, trap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.tool_path import found_only_inside

        _evil(trap["repo"], "bin", "rust-analyzer", trap["marker"])
        monkeypatch.chdir(trap["repo"])
        for entry in (str(trap["repo"] / "bin"), "bin"):
            env = {"PATH": os.pathsep.join([entry, _SYSTEM_PATH])}
            said = found_only_inside("rust-analyzer", trap["repo"], env)
            assert said is not None and "only through a PATH entry" in said, entry
        assert not _fired(trap["marker"])

    def test_a_copy_outside_or_none_at_all_says_nothing(self, trap: "dict[str, Path]") -> None:
        from hypergumbo_core.tool_path import found_only_inside

        _honest(trap["outside"], "rust-analyzer")
        env = {"PATH": os.pathsep.join([str(trap["outside"]), _SYSTEM_PATH])}
        assert found_only_inside("rust-analyzer", trap["repo"], env) is None
        assert found_only_inside("no-such-tool-xyz", trap["repo"], env) is None

    def test_the_repositorys_path_is_shown_not_obeyed(self, tmp_path: Path) -> None:
        from hypergumbo_core.tool_path import found_only_inside

        repo = tmp_path / "repo"
        tool = _script(repo / "b\x1b]0;x\x07" / "rust-analyzer", "exit 0\n")
        said = found_only_inside("rust-analyzer", repo, {"PATH": str(tool.parent)})
        assert said is not None and "\x1b" not in said and "\\x1b]0;x\\x07" in said


class TestTheRustAnalyzerNoticeSaysWhatRan:
    def _notice(self, repo: Path) -> str:
        from hypergumbo_core.partial_install_warnings import check_partial_install_warnings
        from hypergumbo_core.profile import detect_profile
        from hypergumbo_core.linkers.registry import LinkerContext

        warnings = check_partial_install_warnings(
            detect_profile(repo), LinkerContext(repo_root=repo, symbols=[], edges=[]), emit_warnings=False,
            repo_root=repo)
        return "\n".join(w.message for w in warnings if w.category == "rust_analyzer_optin")

    def test_enabled_but_refused_is_not_active(
        self, refused_trap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HYPERGUMBO_RUST_ANALYZER", "1")
        said = self._notice(refused_trap["repo"])
        assert "ACTIVE" not in said and "IS RUNNING" not in said
        assert said.startswith("rust-analyzer backend requested for this run but NOT running: ")
        assert "resolves inside the analysed repository" in said
        assert not _fired(refused_trap["marker"])

    def test_enabled_and_missing_is_not_active(
        self, trap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (trap["repo"] / "a.rs").write_text("fn main() {}\n")
        monkeypatch.setenv("PATH", _SYSTEM_PATH)
        monkeypatch.setenv("HYPERGUMBO_RUST_ANALYZER", "1")
        said = self._notice(trap["repo"])
        assert "not installed, or does not answer --version" in said and "ACTIVE" not in said

    def test_not_enabled_and_refused_is_not_not_installed(
        self, refused_trap: "dict[str, Path]",
    ) -> None:
        said = self._notice(refused_trap["repo"])
        assert said.startswith("rust-analyzer is not used: ")
        assert "not installed" not in said and "rustup component add" not in said

    def test_enabled_and_available_is_active(
        self, trap: "dict[str, Path]", monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control: the present-tense disclosure stays when the backend runs."""
        (trap["repo"] / "a.rs").write_text("fn main() {}\n")
        _honest(trap["outside"], "rust-analyzer")
        monkeypatch.setenv("PATH", os.pathsep.join([str(trap["outside"]), _SYSTEM_PATH]))
        monkeypatch.setenv("HYPERGUMBO_RUST_ANALYZER", "1")
        assert self._notice(trap["repo"]).startswith("rust-analyzer backend ACTIVE for this run")


@pytest.mark.parametrize("backend", ["rust-analyzer", "scip-python", "scip-java", "scip-typescript", "scip-go"])
class TestTheBackendFlagSaysARefusal:
    def test_refused(self, refused_trap: "dict[str, Path]", backend: str,
                     capsys: Any) -> None:
        from hypergumbo_core import cli

        with pytest.raises(SystemExit) as exit_:
            cli._ensure_backend_or_exit(backend, refused_trap["repo"])
        err = capsys.readouterr().err
        assert exit_.value.code == 2
        assert "resolves inside the analysed repository" in err
        assert "To set it up" not in err
        assert f"holds {backend} before it on PATH" in err
        assert not _fired(refused_trap["marker"])

    def test_missing_says_how_to_set_it_up(self, trap: "dict[str, Path]", backend: str,
                                           capsys: Any,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
        from hypergumbo_core import cli

        monkeypatch.setenv("PATH", str(trap["outside"]))
        with pytest.raises(SystemExit):
            cli._ensure_backend_or_exit(backend, trap["repo"])
        err = capsys.readouterr().err
        assert f"To set it up:  hypergumbo install-backend {backend}" in err and "resolves inside" not in err
