# SPDX-License-Identifier: AGPL-3.0-or-later
"""A pulled frameworks file adds to a definition, however it was vouched for.

A file of the reader's own for a framework hypergumbo ships REPLACES the
shipped definition; a file someone else wrote holds a few rows, and nobody
who vouches for one pulled row means to discard the rest. The reader vouches
by command (the line becomes ``provenance: vouched``) or by deleting the
line, which the messages that withhold a community file's rows advise. Both
must add. A pulled file is known by the name a pull gave it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import framework_patterns as fp
from hypergumbo_core.plugin_commands import pulled_file_id

PULLED = "00-social--aaaaaaaa--bbbbbbbb.yaml"
ONE_ROW = ("id: flask\nlanguage: python\npatterns:\n"
           "  - concept: route\n    decorator: \"^zz_route$\"\n")


@pytest.fixture
def channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "hypergumbo" / "frameworks.d"
    folder.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    fp.clear_pattern_cache()
    yield folder
    fp.clear_pattern_cache()


def _flask(folder: Path, name: str, head: str) -> int:
    for old in folder.glob("*.yaml"):
        old.unlink()
    (folder / name).write_text(head + ONE_ROW)
    fp.clear_pattern_cache()
    definition = fp.load_framework_patterns("flask")
    assert definition is not None
    return len(definition.patterns)


def test_a_pull_s_file_name_is_told_from_any_other() -> None:
    assert pulled_file_id(PULLED) == "bbbbbbbb"
    assert pulled_file_id(Path("/c/frameworks.d") / PULLED) == "bbbbbbbb"
    for other in ("flask.yaml", "00-social--aaaaaaaa--bbbbbbbb--rows.yaml",
                  "00-social--AAAAAAAA--bbbbbbbb.yaml", "x" + PULLED):
        assert pulled_file_id(other) is None, other


def test_a_pulled_flask_row_is_added_whichever_way_the_reader_vouched(channel: Path) -> None:
    """Deleting the line is what the messages that withhold a community
    file's rows tell the reader to do. For a pulled one-row file that must
    not discard the 30 other Flask rows."""
    fp.clear_pattern_cache()
    shipped = len(fp.load_framework_patterns("flask").patterns)
    assert shipped > 1
    assert _flask(channel, PULLED, "provenance: community\n") == shipped + 1
    assert _flask(channel, PULLED, "provenance: vouched\n") == shipped + 1
    assert _flask(channel, PULLED, "") == shipped + 1, "the line deleted by hand"
    # Control: the same row in a file the reader named is a definition.
    assert _flask(channel, "flask.yaml", "") == 1
