# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/framework_patterns.py, packages/hypergumbo-core/src/hypergumbo_core/yaml_catalogs.py
"""A frameworks file the reader vouched for by command ADDS to the definition.

A file of the reader's own in ``frameworks.d`` (no provenance line) replaces
the shipped definition of its framework whole: it is a complete description
of one convention. A file that came from someone else and was vouched for
(``provenance: vouched``) holds a few rows. Treated as the reader's own it
would throw the shipped definition away and keep those rows, which nobody who
vouches for one row means. So its rows are trusted and added.

Three arms on one framework hypergumbo ships: the reader's own file
replaces, a community file adds and stays community, a vouched file adds and
is trusted.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import framework_patterns as fp
from hypergumbo_core.yaml_catalogs import (
    PROVENANCE_VOUCHED,
    declares_community,
    declares_vouched,
)

ROW = ("id: flask\nlanguage: python\n"
       "patterns:\n  - concept: route\n    decorator: '^zz_only_here$'\n")


@pytest.fixture
def channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    directory = tmp_path / "config" / "hypergumbo" / "frameworks.d"
    directory.mkdir(parents=True)
    fp.clear_pattern_cache()
    yield directory
    fp.clear_pattern_cache()


def _flask() -> fp.FrameworkPatternDef:
    fp.clear_pattern_cache()
    found = fp.load_framework_patterns("flask")
    assert found is not None
    return found


def _mine(definition: fp.FrameworkPatternDef) -> list:
    return [p for p in definition.patterns if p.decorator == "^zz_only_here$"]


def test_the_value_is_neither_builtin_nor_community() -> None:
    assert PROVENANCE_VOUCHED == "vouched"
    assert declares_vouched({"provenance": "vouched"}) is True
    assert declares_community({"provenance": "vouched"}) is False
    for other in ({"provenance": "community"}, {"provenance": "builtin"}, {}, None, ["vouched"]):
        assert declares_vouched(other) is False


def test_a_vouched_file_adds_its_rows_to_the_shipped_definition(channel: Path) -> None:
    shipped = len(_flask().patterns)
    assert shipped > 1
    (channel / "00-shared.yaml").write_text(f"provenance: vouched\n{ROW}")
    with_vouched = _flask()
    assert len(with_vouched.patterns) == shipped + 1 and len(_mine(with_vouched)) == 1


def test_the_reader_s_own_file_still_replaces_the_definition(channel: Path) -> None:
    """The control: the same rows with no provenance line."""
    (channel / "00-shared.yaml").write_text(ROW)
    own = _flask()
    assert len(own.patterns) == 1 and len(_mine(own)) == 1


def test_a_vouched_row_is_trusted_where_a_community_row_is_not(channel: Path) -> None:
    """A community frameworks row may not put its own words into what it
    extracts; a vouched one may, like any row of the reader's own."""
    literal = ("id: flask\nlanguage: python\npatterns:\n  - concept: route\n"
               "    decorator: '^zz_only_here$'\n    extract:\n      path: 'literal:/zz'\n")
    (channel / "00-shared.yaml").write_text(f"provenance: community\n{literal}")
    as_community = _mine(_flask())
    (channel / "00-shared.yaml").write_text(f"provenance: vouched\n{literal}")
    as_vouched = _mine(_flask())
    assert len(as_vouched) == 1 and as_vouched[0].extract == {"path": "literal:/zz"}
    assert not as_community or as_community[0].extract != {"path": "literal:/zz"}


def test_vouched_files_alone_are_the_definition_of_an_unshipped_framework(
        channel: Path) -> None:
    text = ROW.replace("id: flask", "id: zzframework")
    (channel / "00-a.yaml").write_text(f"provenance: vouched\n{text}")
    (channel / "00-b.yaml").write_text(
        f"provenance: vouched\n{text.replace('zz_only_here', 'zz_second')}")
    fp.clear_pattern_cache()
    found = fp.load_framework_patterns("zzframework")
    assert found is not None and [p.decorator for p in found.patterns] == [
        "^zz_only_here$", "^zz_second$"]


def test_a_vouched_file_adds_to_the_reader_s_own_definition_too(channel: Path) -> None:
    (channel / "10-own.yaml").write_text(ROW.replace("zz_only_here", "zz_own"))
    (channel / "00-shared.yaml").write_text(f"provenance: vouched\n{ROW}")
    found = _flask()
    assert [p.decorator for p in found.patterns] == ["^zz_own$", "^zz_only_here$"]
