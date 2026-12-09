# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/agent-notes``: the notes field is never blanked by accident.

``agent-notes --set "$(cat F)"`` with F missing passes an empty string. A
``--set`` or ``--append`` of empty or whitespace-only text is refused (exit 2,
the notes untouched); ``--clear`` is the one way to remove the notes on purpose.
The script runs as a subprocess with ``AGENT_NOTES_FILE`` pointing at a temporary
file, as the session-start hook reads it.
"""
# covers: scripts/agent-notes
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "agent-notes"


def _run(notes: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "AGENT_NOTES_FILE": str(notes)}
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, env=env)


def _notes(path: Path) -> str | None:
    return json.loads(path.read_text()).get("notes")


@pytest.mark.parametrize("flag", ["--set", "--append"])
@pytest.mark.parametrize("text", ["", "   ", "\n\t\n"])
def test_empty_text_is_refused_and_notes_kept(tmp_path: Path, flag: str, text: str) -> None:
    notes = tmp_path / "agent_notes.json"
    assert _run(notes, "--set", "keep me").returncode == 0
    result = _run(notes, flag, text)
    assert result.returncode == 2
    assert "--clear" in result.stderr
    assert _notes(notes) == "keep me"


def test_set_and_append_write_text(tmp_path: Path) -> None:
    notes = tmp_path / "agent_notes.json"
    assert _run(notes, "--set", "first").returncode == 0
    assert _run(notes, "--append", "second").returncode == 0
    assert _notes(notes) == "first\nsecond"
    assert _run(notes, "--show").stdout == "first\nsecond\n"


def test_clear_still_removes_the_notes(tmp_path: Path) -> None:
    notes = tmp_path / "agent_notes.json"
    assert _run(notes, "--set", "gone soon").returncode == 0
    assert _run(notes, "--clear").returncode == 0
    assert _notes(notes) is None
