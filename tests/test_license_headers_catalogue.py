# SPDX-License-Identifier: AGPL-3.0-or-later
"""The license split: shipped catalogue data is ODbL-1.0, code beside it AGPL."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _script():
    path = ROOT / "scripts" / "license-headers"
    loader = importlib.machinery.SourceFileLoader("license_headers", str(path))
    spec = importlib.util.spec_from_loader("license_headers", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_the_catalogue_list_is_the_catalogue_registry():
    from hypergumbo_core.yaml_catalogs import YAML_CATALOGS

    assert set(_script().CATALOGUE_DIRS) == {s.directory for s in YAML_CATALOGS}


def test_catalogue_yaml_is_odbl_and_its_code_is_not():
    lh = _script()
    core = "packages/hypergumbo-core/src/hypergumbo_core/"
    assert lh.is_catalogue_data(core + "frameworks/flask.yaml")
    assert lh.is_catalogue_data(core + "url_folding/string_interpolation.yaml")
    assert not lh.is_catalogue_data(core + "url_folding/__init__.py")
    assert not lh.is_catalogue_data(core + "url_folding/SCOPE.md")
    assert not lh.is_catalogue_data(core + "frameworksx/a.yaml")
    assert not lh.is_catalogue_data("docs/frameworks/a.yaml")


def test_every_shipped_catalogue_file_says_odbl():
    lh = _script()
    core = ROOT / lh.CATALOGUE_ROOT
    files = [p for d in lh.CATALOGUE_DIRS for p in (core / d).rglob("*.yaml")]
    assert files
    for path in files:
        assert path.read_text(encoding="utf-8").splitlines()[0] == lh.ODBL_HASH, path
    assert (core / "ODbL-1.0.txt").read_text(encoding="utf-8").startswith(
        "## Open Data Commons Open Database License (ODbL)")
    assert (core / "LicenseRef-DbCL-1.0.txt").read_text(encoding="utf-8").startswith(
        "ODC Database Contents License (DbCL)")
    assert lh.ODBL_HASH.endswith("ODbL-1.0 AND LicenseRef-DbCL-1.0")
