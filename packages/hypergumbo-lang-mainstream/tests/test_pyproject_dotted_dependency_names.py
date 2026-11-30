# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/toml_config.py
"""A ``[project].dependencies`` entry is named by its whole distribution name
(WI-nitud part 1).

That one table was parsed by its own regex, ``^([a-zA-Z0-9_-]+)``, which stops
at the first ``.``: ``zope.interface>=5`` was a node named ``zope`` and
``ruamel.yaml`` one named ``ruamel``, while every other table of the same
manifest (``[tool.poetry.dependencies]``, ``[build-system]``, ...) names its
entries with ``py_deps.pep508_name`` and keeps ``zope.event`` whole. Two
dotted names with one head (``zope.interface``, ``zope.schema``) were one
name, one stable id, split only by their order. The table now uses
``pep508_name`` too. The name is in the node's stable id (the backstop's
unscoped table value), so a dotted name's id moves; an undotted one's does
not.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import (
    make_dependency_stable_id,
    populate_kind_stable_ids,
    split_within_file_stable_id_collisions,
)
from hypergumbo_lang_mainstream.toml_config import analyze_toml_files

MANIFEST = """[project]
name = "demo"
version = "0.1"
dependencies = ["zope.interface>=5", "zope.schema", "ruamel.yaml", "requests>=2", "pytest[testing]>=7"]

[tool.poetry.dependencies]
"zope.event" = "^4"

[build-system]
requires = ["setuptools>=61", "zope.deprecation"]
"""


def _dependencies(root: Path) -> list:
    root.mkdir()
    (root / "pyproject.toml").write_text(MANIFEST)
    symbols = list(analyze_toml_files(root).symbols)
    populate_kind_stable_ids(symbols)
    split_within_file_stable_id_collisions(symbols)
    return [s for s in symbols if s.kind == "dependency"]


def test_a_dotted_name_is_kept_whole(tmp_path: Path) -> None:
    deps = _dependencies(tmp_path / "a")
    runtime = [d for d in deps if not (d.meta or {}).get("dependency_scope")
               and d.span.start_line == 4]
    assert [d.name for d in runtime] == [
        "zope.interface", "zope.schema", "ruamel.yaml", "requests", "pytest",
    ]
    # each is the unscoped table value of its own name: no occurrence split
    for d in runtime:
        assert d.stable_id == make_dependency_stable_id("toml", "pyproject.toml", d.name)
    # control: the other tables name their entries as before
    names = {d.name for d in deps}
    assert {"zope.event", "zope.deprecation", "setuptools"} <= names
    assert "zope" not in names and "ruamel" not in names
