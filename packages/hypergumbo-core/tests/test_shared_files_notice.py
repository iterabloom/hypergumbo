# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/shared_files_notice.py
"""The first analysis after shared catalogue files arrived says so, once.

The command that installs the files leaves a note in the reader's config
folder; the analysis prints one stderr line and records, in the cache folder,
the batch it said. Each property has the arm that would hide a false pass:
the line is printed at all, a second run is silent, and a later arrival is
said again with its own count.
"""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from hypergumbo_core import plugin_commands, shared_files_notice as notice

LINE = "shared catalogue file(s) arrived since your last analysis"


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    (tmp_path / "config" / "hypergumbo").mkdir(parents=True)
    monkeypatch.setattr(plugin_commands, "installed_commands", lambda: frozenset())
    return tmp_path


def _said() -> str:
    stream = io.StringIO()
    notice.announce(stream)
    return stream.getvalue()


def test_the_two_files_are_in_the_config_folder_and_the_cache_folder(homes: Path) -> None:
    assert notice.note_path() == homes / "config" / "hypergumbo" / "new-shared-files"
    assert notice.said_path() == homes / "cache" / "hypergumbo" / "shared-files-said"


def test_nothing_arrived_nothing_is_said_or_written(homes: Path) -> None:
    assert _said() == ""
    notice.note_arrived(0)
    assert not notice.note_path().exists() and not notice.said_path().exists()


def test_the_line_is_said_once_with_the_count(homes: Path) -> None:
    notice.note_arrived(3)
    first = _said()
    assert first.startswith(f"hypergumbo: 3 {LINE}") and first.count("\n") == 1
    assert "this run can report more than the last one did" in first
    assert _said() == ""
    # The note is still there: only the cache folder was written.
    batch, count = notice.note_path().read_text().split()
    assert count == "3" and notice.said_path().read_text().strip() == batch


def test_files_that_arrive_before_the_line_is_said_are_counted_together(homes: Path) -> None:
    notice.note_arrived(3)
    notice.note_arrived(2)
    assert f"hypergumbo: 5 {LINE}" in _said()


def test_files_that_arrive_after_it_was_said_are_a_new_batch(homes: Path) -> None:
    notice.note_arrived(3)
    assert _said()
    notice.note_arrived(2)
    assert f"hypergumbo: 2 {LINE}" in _said()
    assert _said() == ""


def test_a_cleared_cache_folder_has_the_last_batch_said_again(homes: Path) -> None:
    notice.note_arrived(3)
    assert _said()
    notice.note_arrived(2)
    assert _said()
    notice.said_path().unlink()
    assert f"hypergumbo: 2 {LINE}" in _said()
    assert _said() == ""


def test_a_cache_folder_that_cannot_be_written_has_it_said_each_time(
        homes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    notice.note_arrived(1)

    def refuse(path: Path, content: str) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(notice, "cache_write", refuse)
    assert _said() and _said()


@pytest.mark.parametrize("text", [
    "", "garbage", "abc 0", "abc -2", "abc many", "a/b 3", "abc 3 extra", "\xff\xfe",
])
def test_a_note_that_does_not_read_is_no_note(homes: Path, text: str) -> None:
    notice.note_path().write_bytes(text.encode("latin-1"))
    assert _said() == ""
    # The next arrival starts over.
    notice.note_arrived(4)
    assert f"hypergumbo: 4 {LINE}" in _said()


def test_a_said_file_that_does_not_read_is_nothing_said(homes: Path) -> None:
    notice.note_arrived(1)
    notice.said_path().parent.mkdir(parents=True)
    notice.said_path().write_bytes(b"\xff\xfe")
    assert _said()


def test_the_listing_command_is_named_only_when_it_is_installed(
        homes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    notice.note_arrived(1)
    assert "`hypergumbo" not in _said()
    monkeypatch.setattr(plugin_commands, "installed_commands", lambda: frozenset({"social"}))
    assert plugin_commands.shared_files_hint() == " `hypergumbo social vouched` lists them."
    notice.note_arrived(1)
    assert _said().rstrip().endswith("same code. `hypergumbo social vouched` lists them.")


def test_an_analysis_says_it_on_stderr_and_the_next_one_does_not(
        homes: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Through the command: ``survey`` is where an analysis starts."""
    from hypergumbo_core.cli import main as hypergumbo

    repo = homes / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def main():\n    return 1\n")
    notice.note_arrived(2)
    for expected in (1, 0):
        capsys.readouterr()
        assert hypergumbo(["survey", str(repo), "--out", str(homes / "survey.json")]) == 0
        said = capsys.readouterr()
        assert said.err.count(f"hypergumbo: 2 {LINE}") == expected
        assert LINE not in said.out
