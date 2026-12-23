# SPDX-License-Identifier: AGPL-3.0-or-later
"""A full disk, a refused write and Ctrl-C are not bugs, and are not reported as one.

The top-level safety net answered every uncaught exception with "internal
error ... This is a bug" and exit 70. A full disk (ENOSPC), an exceeded
quota (EDQUOT), a read-only file system (EROFS) and a refused permission
(EACCES, EPERM) are conditions of the machine: told it is a bug, the reader
goes looking in the code. Each now gets one message naming the condition
and the path when the error carries one, and exit 74 (``EXIT_ENVIRONMENT``,
the sysexits number for an I/O error), a code no command answers with.

The same conditions reach a run that only prints: ``hypergumbo sketch . >
/dev/full`` fails at the flush of stdout, after the command returned. An
interpreter whose shutdown flush fails exits 120 with "Exception ignored";
``main`` flushes first and answers 74.

Ctrl-C printed a traceback of thirty lines; it prints one line and exits
130, the status a shell reports for an interrupted program.

Any other ``OSError`` is still an internal error: a file hypergumbo itself
expected and did not find is a bug until shown otherwise.
"""
from __future__ import annotations

import errno
import io
import subprocess
import sys

import pytest

from hypergumbo_core import cli


def _command(monkeypatch: pytest.MonkeyPatch, body) -> None:  # type: ignore[no-untyped-def]
    """Route ``hypergumbo cache-status`` to ``body`` (build_parser reads the global)."""
    monkeypatch.setattr(cli, "cmd_cache_status", body)


def _raises(exc: BaseException):  # type: ignore[no-untyped-def]
    def body(_args) -> int:  # type: ignore[no-untyped-def]
        raise exc
    return body


@pytest.mark.parametrize(("number", "words"), [
    (errno.ENOSPC, "the disk is full (ENOSPC)"),
    (errno.EDQUOT, "the disk quota is exceeded (EDQUOT)"),
    (errno.EROFS, "the file system is read-only (EROFS)"),
    (errno.EACCES, "permission denied (EACCES)"),
    (errno.EPERM, "the operation is not permitted (EPERM)"),
])
def test_a_condition_of_the_machine_is_named_and_exits_74(
        number: int, words: str, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    _command(monkeypatch, _raises(OSError(number, "os says so", "/data/out/survey.json")))
    assert cli.main(["cache-status"]) == 74 == cli.EXIT_ENVIRONMENT
    err = capsys.readouterr().err
    assert f"hypergumbo: {words}: /data/out/survey.json" in err
    assert "not a bug in hypergumbo" in err
    assert "internal error" not in err and "This is a bug" not in err


def test_a_condition_with_no_path_is_still_named(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _command(monkeypatch, _raises(OSError(errno.ENOSPC, "No space left on device")))
    assert cli.main(["cache-status"]) == 74
    assert "hypergumbo: the disk is full (ENOSPC)\n" in capsys.readouterr().err


def test_a_path_is_shown_never_obeyed_by_the_terminal(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _command(monkeypatch, _raises(PermissionError(errno.EACCES, "denied", "/x/\x1b[2Jy")))
    assert cli.main(["cache-status"]) == 74
    assert "\x1b" not in capsys.readouterr().err


def test_any_other_os_error_is_still_an_internal_error(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _command(monkeypatch, _raises(FileNotFoundError(errno.ENOENT, "No such file", "/x/y")))
    assert cli.main(["cache-status"]) == 70
    assert "internal error: FileNotFoundError" in capsys.readouterr().err


def test_debug_still_gives_the_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    _command(monkeypatch, _raises(OSError(errno.ENOSPC, "No space left on device", "/x")))
    with pytest.raises(OSError, match="No space left"):
        cli.main(["--debug", "cache-status"])


def test_ctrl_c_is_one_line_and_exit_130(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _command(monkeypatch, _raises(KeyboardInterrupt()))
    assert cli.main(["cache-status"]) == 130 == cli.EXIT_INTERRUPTED
    assert capsys.readouterr().err == "hypergumbo: interrupted; nothing more was written.\n"


class _FullDevice(io.StringIO):
    """A stream on a full device as a buffered writer meets it: ``write``
    takes the text, and the flush is what raises ENOSPC, every time."""

    def __init__(self, fd: int, number: int = errno.ENOSPC) -> None:
        super().__init__()
        self._fd = fd
        self._number = number
        self.pending = False

    def write(self, s: str) -> int:
        self.pending = True
        return len(s)

    def flush(self) -> None:
        if self.pending:
            raise OSError(self._number, "os says so")

    def fileno(self) -> int:
        return self._fd


@pytest.fixture
def pointed_at_devnull(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    fds: list[int] = []
    monkeypatch.setattr(cli, "_point_stream_at_devnull", lambda stream: fds.append(stream.fileno()))
    return fds


def _prints(_args) -> int:  # type: ignore[no-untyped-def]
    print("a line of output")
    return 0


def test_output_onto_a_full_device_exits_74_and_quiets_the_stream(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        pointed_at_devnull: list[int]) -> None:
    monkeypatch.setattr(cli.sys, "stdout", _FullDevice(fd=51))
    _command(monkeypatch, _prints)
    assert cli.main(["cache-status"]) == 74
    assert pointed_at_devnull == [51]
    assert "hypergumbo: the disk is full (ENOSPC)" in capsys.readouterr().err


def test_help_onto_a_full_device_exits_74(
        monkeypatch: pytest.MonkeyPatch, pointed_at_devnull: list[int]) -> None:
    monkeypatch.setattr(cli.sys, "stdout", _FullDevice(fd=51))
    assert cli.main(["--help"]) == 74
    assert pointed_at_devnull == [51]


def test_a_full_stderr_alone_exits_74_without_a_second_failure(
        monkeypatch: pytest.MonkeyPatch, pointed_at_devnull: list[int]) -> None:
    monkeypatch.setattr(cli.sys, "stderr", _FullDevice(fd=52))

    def warns(_args) -> int:  # type: ignore[no-untyped-def]
        print("a warning", file=sys.stderr)
        return 0

    _command(monkeypatch, warns)
    assert cli.main(["cache-status"]) == 74
    assert pointed_at_devnull == [52]


def test_a_broken_pipe_still_answers_141_beside_a_full_device(
        monkeypatch: pytest.MonkeyPatch, pointed_at_devnull: list[int]) -> None:
    monkeypatch.setattr(cli.sys, "stdout", _FullDevice(fd=51, number=errno.EPIPE))
    _command(monkeypatch, _prints)
    assert cli.main(["cache-status"]) == 141


def test_a_stream_failing_for_another_reason_is_left_alone(
        monkeypatch: pytest.MonkeyPatch, pointed_at_devnull: list[int]) -> None:
    monkeypatch.setattr(cli.sys, "stdout", _FullDevice(fd=51, number=errno.EIO))
    _command(monkeypatch, _prints)
    assert cli.main(["cache-status"]) == 0
    assert pointed_at_devnull == []


@pytest.mark.parametrize("argv", [["cache-status"], ["--version"]])
def test_the_exit_status_onto_dev_full_is_74_not_120(argv: list[str]) -> None:
    """The 120 is decided by the interpreter's shutdown, after ``main`` has
    returned, so only a real process shows it.

    NOT COVERED, and not coverable from ``main``: ``--help`` onto a full
    device. The help text is larger than the stream's buffer, so argparse's
    write goes straight to the device, fails, and argparse swallows the
    error: nothing is left pending, the process exits 0 and no help was
    printed. ``--version`` is short enough to stay in the buffer until
    ``main`` flushes it."""
    code = f"import sys; from hypergumbo_core.cli import main; sys.exit(main({argv!r}))"
    with open("/dev/full", "w") as full:
        done = subprocess.run(
            [sys.executable, "-c", code], stdout=full, stderr=subprocess.PIPE, text=True,
            check=False, timeout=120)
    assert done.returncode == 74, done.stderr
    assert "the disk is full (ENOSPC)" in done.stderr
    assert "Exception ignored" not in done.stderr
