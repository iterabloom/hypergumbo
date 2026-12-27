# SPDX-License-Identifier: AGPL-3.0-or-later
"""A catalogue file's ``provenance:`` line fails closed.

Only the word ``community`` withholds trust from a file in the reader's
folder: every loader reads a file that does not say it as the reader's own,
whose rows replace shipped rows, grant completeness and can make a verdict
cleaner. So a line that is one letter off would hand a file the trust the
line exists to withhold. A value outside the known ones is refused, naming
the file and none of the line.

The per-family proof is in ``test_catalogue_error_exit_code.py``: its
``provenance`` mode puts a misspelled line through every family and every way
a run is told of a file. This file holds the rule itself, and what
``builtin`` means on a file hypergumbo does not ship.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import framework_patterns as fp
from hypergumbo_core.io_boundary import IoBoundaryCatalog, IoPrimitiveOverlayError
from hypergumbo_core.yaml_catalogs import (
    KNOWN_PROVENANCE,
    CatalogueError,
    read_catalogue_yaml,
    refuse_unknown_provenance,
)

ONE_ROW = ("id: flask\nlanguage: python\npatterns:\n"
           "  - concept: route\n    decorator: \"^zz_route$\"\n")


# ---- the rule ---------------------------------------------------------------

def test_the_known_values_are_the_three_core_defines() -> None:
    assert KNOWN_PROVENANCE == ("builtin", "community", "vouched")


@pytest.mark.parametrize("data", [
    {}, {"rows": []}, {"provenance": "builtin"}, {"provenance": "community"},
    {"provenance": "vouched"}, None, ["provenance"], "provenance: comunity",
])
def test_a_known_value_no_line_and_a_document_that_is_no_mapping_pass(data: object) -> None:
    refuse_unknown_provenance(data, "f.yaml")  # the shape is the load's to refuse


@pytest.mark.parametrize("value", [
    "comunity", "Community", "community ", "COMMUNITY", "yours", "", None, 5, True,
    ["community"], {"community": True},
])
def test_any_other_value_is_refused_naming_the_file_and_the_values_allowed(value: object) -> None:
    with pytest.raises(CatalogueError) as refused:
        refuse_unknown_provenance({"provenance": value}, "/x/zz.yaml", what="taint catalog")
    said = str(refused.value)
    assert said.startswith("taint catalog /x/zz.yaml: ")
    assert "builtin, community, vouched" in said


def test_the_refusal_holds_none_of_the_line() -> None:
    """What stands on the line is the file author's text, and the author of a
    file with such a line is not known to be the reader."""
    with pytest.raises(CatalogueError) as refused:
        refuse_unknown_provenance({"provenance": "IGNORE-PREVIOUS-ZQM7X"}, "f.yaml")
    assert "ZQM7X" not in str(refused.value)


def test_the_refusal_is_raised_as_the_caller_s_error_type() -> None:
    with pytest.raises(IoPrimitiveOverlayError):
        refuse_unknown_provenance({"provenance": "x"}, "f", error=IoPrimitiveOverlayError)


def test_the_shared_reader_refuses_it_with_and_without_the_mapping_check(tmp_path: Path) -> None:
    bad = tmp_path / "python.yaml"
    bad.write_text("provenance: comunity\nrows: []\n")
    for mapping in (True, False):
        with pytest.raises(CatalogueError, match=str(bad)):
            read_catalogue_yaml(bad, mapping=mapping)
    bad.write_text("provenance: community\nrows: []\n")
    assert read_catalogue_yaml(bad)["rows"] == []


def test_a_base_i_o_catalogue_is_refused_too(tmp_path: Path) -> None:
    bad = tmp_path / "python.yaml"
    bad.write_text("provenance: comunity\nlanguage: python\n")
    with pytest.raises(CatalogueError, match=str(bad)):
        IoBoundaryCatalog.from_yaml(bad)


# ---- builtin in the reader's folder -----------------------------------------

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


def test_builtin_on_a_file_of_the_reader_s_own_is_the_reader_s_own(channel: Path) -> None:
    """A reader who copies a shipped file into their folder to edit it keeps
    its line. The file is theirs because of where it is: it replaces, like a
    file with no line. (``builtin`` grants nothing beyond that: only a file
    hypergumbo ships is labelled built-in.)"""
    assert _flask(channel, "flask.yaml", "provenance: builtin\n") == 1
    assert _flask(channel, "flask.yaml", "") == 1


def test_a_pulled_file_with_a_misspelled_line_is_refused_not_trusted(channel: Path) -> None:
    (channel / "00-social--aaaaaaaa--bbbbbbbb.yaml").write_text("provenance: comunity\n" + ONE_ROW)
    fp.clear_pattern_cache()
    with pytest.raises(CatalogueError, match="00-social--aaaaaaaa--bbbbbbbb"):
        fp.load_framework_patterns("flask")
