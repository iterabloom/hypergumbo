# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`hypergumbo_core.rust_analyzer_install` (WI-dotud)."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Optional

import pytest

from hypergumbo_core.rust_analyzer_install import (
    install_rust_analyzer,
    is_rust_analyzer_available,
    uninstall_rust_analyzer,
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


# ---------------------------------------------------------------------------
# is_rust_analyzer_available
# ---------------------------------------------------------------------------


class TestIsAvailable:
    def test_returns_false_when_missing(self) -> None:
        """which() returns None → False without invoking runner.

        The smoke-test runner must not be called when the binary is
        not even resolvable; otherwise we'd waste a subprocess on a
        path we know doesn't exist.
        """
        def _runner(*_a, **_kw):  # pragma: no cover — must not fire
            raise AssertionError("runner called when which returned None")

        assert is_rust_analyzer_available(
            which=_which_missing, runner=_runner,
        ) is False

    def test_default_which_is_shutil(self) -> None:
        """Without an override, the resolver is shutil.which.

        The assertion tolerates either outcome — the test env may or
        may not have rust-analyzer installed; the contract is only that
        a bool is returned and no exception is raised.
        """
        result = is_rust_analyzer_available()
        assert isinstance(result, bool)

    def test_smoke_test_passes_when_binary_works(self) -> None:
        """Binary resolves AND ``--version`` exits 0 → available.

        Captures the happy path: rust-analyzer is installed via
        ``rustup component add rust-analyzer``, the proxy resolves to
        a real binary that prints its version and exits 0.
        """
        def _runner(cmd, *, capture_output, timeout, **_kw):
            assert cmd == ["/fake/bin/rust-analyzer", "--version"]
            assert capture_output is True
            assert timeout == 5.0
            return _Completed(returncode=0, stdout=b"rust-analyzer 1.83.0\n")

        assert is_rust_analyzer_available(
            which=_which_found, runner=_runner,
        ) is True

    def test_smoke_test_fails_when_binary_exits_nonzero(self) -> None:
        """Binary resolves but ``--version`` exits nonzero → unavailable.

        Captures the broken-rustup-proxy case. ``~/.cargo/bin/rust-
        analyzer`` is a rustup shim that errors when the actual
        ``rust-analyzer`` rustup component is not installed: the shim
        exits 1 with stderr ``error: Unknown binary 'rust-analyzer'
        in official toolchain ...``. Existence-only detection (the
        prior shape) returned True; the smoke test correctly returns
        False, closing the v5.0.0 silent-fallthrough gap.
        """
        def _runner(cmd, *, capture_output, timeout, **_kw):
            return _Completed(
                returncode=1,
                stderr=(
                    b"error: Unknown binary 'rust-analyzer' in "
                    b"official toolchain "
                    b"'stable-x86_64-unknown-linux-gnu'.\n"
                ),
            )

        assert is_rust_analyzer_available(
            which=_which_found, runner=_runner,
        ) is False

    def test_smoke_test_fails_on_timeout(self) -> None:
        """Subprocess timeout → unavailable (defensive)."""
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        assert is_rust_analyzer_available(
            which=_which_found, runner=_runner,
        ) is False

    def test_smoke_test_fails_on_oserror(self) -> None:
        """Subprocess OSError → unavailable (defensive)."""
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise OSError("permission denied")

        assert is_rust_analyzer_available(
            which=_which_found, runner=_runner,
        ) is False


# ---------------------------------------------------------------------------
# install_rust_analyzer
# ---------------------------------------------------------------------------


class TestInstall:
    def test_missing_rustup_fails_without_invocation(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(*_a, **_kw):  # pragma: no cover — should not fire
            raise AssertionError("runner called when rustup missing")

        ok = install_rust_analyzer(which=_which_missing, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "rustup is not on PATH" in err
        assert "rustup component add rust-analyzer" in err and "Reference: https://" in err

    def test_successful_install(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            assert cmd == [
                "/fake/bin/rustup", "component", "add", "rust-analyzer",
            ]
            assert capture_output is True
            assert timeout == 300.0
            return _Completed()

        ok = install_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is True
        out = capsys.readouterr().out
        assert "Installing rust-analyzer via rustup" in out
        assert "Done" in out

    def test_quiet_mode_suppresses_chatter(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        ok = install_rust_analyzer(
            quiet=True,
            which=_which_found,
            runner=lambda *a, **kw: _Completed(),
        )
        assert ok is True
        out = capsys.readouterr().out
        assert out == ""

    def test_nonzero_exit_reports_stderr(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            return _Completed(returncode=1, stderr=b"toolchain missing")

        ok = install_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "exited 1" in err
        assert "toolchain missing" in err

    def test_timeout_reports_cleanly(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        ok = install_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "timed out" in err

    def test_oserror_reports_cleanly(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise OSError("permission denied")

        ok = install_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "Error invoking rustup" in err
        assert "permission denied" in err

    def test_stderr_str_also_handled(self) -> None:
        """Some runners return stderr as str (CompletedProcess text=True)."""
        def _runner(cmd, *, capture_output, timeout, **_kw):
            return _Completed(
                returncode=1, stderr="already-str",  # type: ignore[arg-type]
            )

        ok = install_rust_analyzer(
            quiet=True, which=_which_found, runner=_runner,
        )
        assert ok is False


# ---------------------------------------------------------------------------
# uninstall_rust_analyzer
# ---------------------------------------------------------------------------


class TestUninstall:
    def test_missing_rustup_is_success_noop(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        ok = uninstall_rust_analyzer(which=_which_missing)
        assert ok is True
        out = capsys.readouterr().out
        assert "rustup not on PATH" in out

    def test_missing_rustup_quiet_mode(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        ok = uninstall_rust_analyzer(quiet=True, which=_which_missing)
        assert ok is True
        assert capsys.readouterr().out == ""

    def test_successful_uninstall(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            assert cmd == [
                "/fake/bin/rustup", "component", "remove", "rust-analyzer",
            ]
            assert timeout == 120.0
            return _Completed()

        ok = uninstall_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is True
        out = capsys.readouterr().out
        assert "Removing rust-analyzer via rustup" in out
        assert "Done" in out

    def test_nonzero_exit_reports_stderr(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            return _Completed(returncode=2, stderr=b"not installed")

        ok = uninstall_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "exited 2" in err
        assert "not installed" in err

    def test_timeout_reports_cleanly(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        ok = uninstall_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "timed out" in err

    def test_oserror_reports_cleanly(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            raise OSError("disk full")

        ok = uninstall_rust_analyzer(which=_which_found, runner=_runner)
        assert ok is False
        err = capsys.readouterr().err
        assert "Error invoking rustup" in err
        assert "disk full" in err

    def test_stderr_str_also_handled(self) -> None:
        def _runner(cmd, *, capture_output, timeout, **_kw):
            return _Completed(
                returncode=1, stderr="already-str",  # type: ignore[arg-type]
            )

        ok = uninstall_rust_analyzer(
            quiet=True, which=_which_found, runner=_runner,
        )
        assert ok is False

    def test_quiet_successful_uninstall(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        ok = uninstall_rust_analyzer(
            quiet=True,
            which=_which_found,
            runner=lambda *a, **kw: _Completed(),
        )
        assert ok is True
        assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# CLI command wrappers
# ---------------------------------------------------------------------------


class TestCmdInstallRustAnalyzer:
    def test_check_when_available_returns_zero(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=True, quiet=False)
        # Also mock the BUG-06 integration check — without this, test-core's
        # isolated CI job (no hypergumbo-lang-rust-analyzer installed) would
        # report rc==1 because the integration row reports "not installed".
        with patch(
            "hypergumbo_core.rust_analyzer_install.is_rust_analyzer_available",
            return_value=True,
        ), patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=True,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 0
        assert "installed" in capsys.readouterr().out

    def test_check_when_unavailable_returns_one(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=True, quiet=False)
        with patch(
            "hypergumbo_core.rust_analyzer_install.is_rust_analyzer_available",
            return_value=False,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 1
        out = capsys.readouterr().out
        assert "not installed" in out
        assert "hypergumbo install-rust-analyzer" in out
        assert "rust-analyzer --version" in out and "Reference: https://" in out

    def test_install_success_returns_zero(self) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=False, quiet=True)
        # Without the integration mock, the BUG-06 gate refuses to install
        # the binary alone (rc=2) — exercise the post-gate success path.
        with patch(
            "hypergumbo_core.rust_analyzer_install.install_rust_analyzer",
            return_value=True,
        ), patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=True,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 0

    def test_install_failure_returns_one(self) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=False, quiet=True)
        with patch(
            "hypergumbo_core.rust_analyzer_install.install_rust_analyzer",
            return_value=False,
        ), patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=True,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 1

    # WI-jinoh / BUG-06: install-rust-analyzer must surface the
    # integration-package-missing case rather than installing the rustup
    # binary into a SCIP-backend-can-never-engage state.

    def test_check_reports_integration_status_when_present(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=True, quiet=False)
        with patch(
            "hypergumbo_core.rust_analyzer_install.is_rust_analyzer_available",
            return_value=True,
        ), patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=True,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "rust-analyzer:" in out
        assert "hypergumbo-lang-rust-analyzer:" in out
        # When both are present, no troubleshooting hint should appear.
        assert "pipx install" not in out

    def test_check_returns_one_and_flags_install_advice_when_integration_missing(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=True, quiet=False)
        with patch(
            "hypergumbo_core.rust_analyzer_install.is_rust_analyzer_available",
            return_value=True,
        ), patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=False,
        ):
            rc = cmd_install_rust_analyzer(args)
        assert rc == 1
        out = capsys.readouterr().out
        assert "hypergumbo-lang-rust-analyzer:" in out
        assert "not installed" in out
        # Install advice must be actionable on existing pipx installs:
        # bare `pipx install 'hypergumbo[rust-analyzer]'` no-ops with
        # "already installed" — needs --force or pipx inject.
        assert "--force" in out
        assert "pipx inject" in out

    def test_install_errors_when_integration_missing(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_install_rust_analyzer

        args = Namespace(check=False, quiet=True)
        with patch(
            "hypergumbo_core.rust_analyzer_install."
            "is_rust_analyzer_integration_installed",
            return_value=False,
        ), patch(
            "hypergumbo_core.rust_analyzer_install.install_rust_analyzer",
        ) as mock_install:
            rc = cmd_install_rust_analyzer(args)
        # Refuse to install the binary alone — it would leave the SCIP
        # backend a silent no-op. install_rust_analyzer must NOT be called.
        assert rc == 2
        mock_install.assert_not_called()
        err = capsys.readouterr().err
        assert "hypergumbo-lang-rust-analyzer" in err
        assert "--force" in err
        assert "pipx inject" in err


class TestIsRustAnalyzerIntegrationInstalled:
    """WI-jinoh / BUG-06: helper that distinguishes the rustup-binary
    availability check from the Python-wrapper-importability check.
    """

    def test_returns_true_when_package_importable(self) -> None:
        from importlib.machinery import ModuleSpec
        from unittest.mock import patch

        from hypergumbo_core.rust_analyzer_install import (
            is_rust_analyzer_integration_installed,
        )

        # Mock find_spec to return a non-None ModuleSpec, simulating an
        # importable package without depending on the optional integration
        # package being installed in the test environment (test-core's
        # isolated CI job has hypergumbo-core only).
        fake_spec = ModuleSpec("hypergumbo_lang_rust_analyzer", loader=None)
        with patch("importlib.util.find_spec", return_value=fake_spec):
            assert is_rust_analyzer_integration_installed() is True

    def test_returns_false_when_package_missing(self) -> None:
        from unittest.mock import patch

        from hypergumbo_core.rust_analyzer_install import (
            is_rust_analyzer_integration_installed,
        )

        with patch("importlib.util.find_spec", return_value=None):
            assert is_rust_analyzer_integration_installed() is False


class TestCmdUninstallRustAnalyzer:
    def test_uninstall_success_returns_zero(self) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_uninstall_rust_analyzer

        args = Namespace(quiet=True)
        with patch(
            "hypergumbo_core.rust_analyzer_install.uninstall_rust_analyzer",
            return_value=True,
        ):
            rc = cmd_uninstall_rust_analyzer(args)
        assert rc == 0

    def test_uninstall_failure_returns_one(self) -> None:
        from argparse import Namespace
        from unittest.mock import patch

        from hypergumbo_core.cli import cmd_uninstall_rust_analyzer

        args = Namespace(quiet=True)
        with patch(
            "hypergumbo_core.rust_analyzer_install.uninstall_rust_analyzer",
            return_value=False,
        ):
            rc = cmd_uninstall_rust_analyzer(args)
        assert rc == 1


# ---------------------------------------------------------------------------
# WI-konaf: the rustup launches act on the DEFAULT toolchain
# ---------------------------------------------------------------------------
#
# rustup acts on the active toolchain, and a ``rust-toolchain.toml`` in its
# working directory or above names that toolchain. The availability probe and
# the index run both ask from elsewhere, so they answer for the user's default
# toolchain (owner ruling 2026-12-13): the install and the uninstall must start
# rustup where no toolchain file of the user's directory is read.


def _pinned_directory(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Make the working directory one whose toolchain file pins a toolchain."""
    typed_in = tmp_path / "a_rust_repo"
    typed_in.mkdir()
    (typed_in / "rust-toolchain.toml").write_text(
        '[toolchain]\nchannel = "1.60.0"\n'
    )
    monkeypatch.chdir(typed_in)
    return typed_in


@pytest.mark.parametrize(
    "launch", [install_rust_analyzer, uninstall_rust_analyzer],
    ids=["install", "uninstall"],
)
class TestRustupStartsOutsideTheTypedDirectory:
    def test_the_runner_is_told_the_neutral_directory(
        self, launch, tmp_path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_core.tool_path import neutral_directory

        typed_in = _pinned_directory(tmp_path, monkeypatch)
        seen: list[object] = []

        def _runner(cmd, **kw):
            seen.append(kw.get("cwd"))
            return _Completed()

        assert launch(quiet=True, which=_which_found, runner=_runner) is True
        assert seen == [neutral_directory()]
        assert seen[0] != str(typed_in)

    def test_a_real_launch_does_not_see_the_toolchain_file(
        self, launch, tmp_path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Through the real ``subprocess.run``: a planted ``rustup`` records
        its working directory and whether a toolchain file is in it."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        record = tmp_path / "record.txt"
        rustup = bin_dir / "rustup"
        rustup.write_text(
            "#!/bin/sh\n"
            f'pwd > "{record}"\n'
            f'if [ -e rust-toolchain.toml ]; then echo pinned >> "{record}"; '
            f'else echo none >> "{record}"; fi\n'
        )
        rustup.chmod(0o755)
        typed_in = _pinned_directory(tmp_path, monkeypatch)

        def _which(name: str, **_: object) -> str:
            return str(rustup)

        assert launch(quiet=True, which=_which) is True
        started_in, toolchain_file = record.read_text().split()
        assert toolchain_file == "none"
        assert started_in != str(typed_in)
