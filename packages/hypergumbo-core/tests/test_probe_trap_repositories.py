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
    root as its working directory, and the outside ``PATH``."""

    @pytest.mark.parametrize("name", sorted(PROBES))
    def test_the_launch(self, tmp_path: Path, name: str) -> None:
        repo = tmp_path / "repo"
        (repo / "bin").mkdir(parents=True)
        seen: dict[str, Any] = {}

        def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            seen.update(kwargs, argv=argv, cwd_existed=Path(kwargs["cwd"]).is_dir())
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        environ = {"PATH": os.pathsep.join([".", "", "relbin", str(repo / "bin"), "/usr/bin"]),
                   "RUSTUP_TOOLCHAIN": "stable"}
        assert PROBES[name](repo_root=repo, environ=environ,
                            which=lambda n, path="": f"/usr/bin/{n}", runner=runner) is True
        assert seen["argv"] == [f"/usr/bin/{name}", "--version"]
        assert seen["env"] == {"PATH": "/usr/bin", "RUSTUP_TOOLCHAIN": "stable"}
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
                             environ={env: "1", "HYPERGUMBO_SCIP_TYPESCRIPT": "0"})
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
        ("scip_java_install", "is_scip_java_available", "scip-java"),
    ])
    def test_the_backend_flags_binary_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        module: str, probe: str, flag: str,
    ) -> None:
        """``--backend <name>`` checks that the backend's binary answers before
        the run; the check is made once the command line names the
        repository, and is handed its root."""
        import importlib

        import hypergumbo_core.cli as cli

        repo = tmp_path / "repo"
        repo.mkdir()
        asked: list[Any] = []
        monkeypatch.setattr(importlib.import_module(f"hypergumbo_core.{module}"), probe,
                            lambda **kw: asked.append(kw.get("repo_root")) or False)
        for name in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_JAVA"):
            monkeypatch.delenv(f"HYPERGUMBO_{name}", raising=False)
        with pytest.raises(SystemExit) as exited:
            cli.main(["survey", str(repo), "--backend", flag])
        assert exited.value.code == 2
        assert asked == [repo.resolve()]


#: The subcommands that analyse a repository: the twelve that build an
#: analysis (``scripts/check-allowlist-commands``' ``ANALYSIS``), jank and run.
ANALYSING = ("sketch", "survey", "slice", "search", "routes", "explain", "symbols",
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
        from hypergumbo_core.tool_path import set_analysis_root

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
            set_analysis_root(previous)
        assert not _fired(trap["marker"])

    def test_no_directory_asked_about_narrows_the_test(self, tmp_path: Path) -> None:
        """The sweep over the one place every launch's ``PATH`` is filtered:
        with R declared, a caller asking about R, any directory below it, an
        unrelated directory or none at all gets no entry inside R, and a link
        from outside into R is refused."""
        from hypergumbo_core.tool_path import outside_path, resolve_outside, set_analysis_root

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
            set_analysis_root(previous)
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
        one, two, boom = tmp_path / "one", tmp_path / "two", tmp_path / "boom"
        for d in (one, two, boom):
            d.mkdir()
        assert cli.main(["symbols", str(one)]) == 0
        assert cli.main(["symbols", str(two)]) == 0
        assert cli.main(["symbols", str(boom)]) == 70
        assert seen == [one.resolve(), two.resolve(), boom.resolve()]
        assert analysis_root() is None
