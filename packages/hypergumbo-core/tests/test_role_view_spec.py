# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the role-view spec vocabulary, validation and discovery.

The spec language is bounded on purpose: every key and every closed-vocabulary
value is checked against the registries it names, and a refusal names the
file. These tests pin that contract and the two-tier discovery (built-in,
then the user's ``role_views.d`` channel replacing by ``name:``).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.role_view_spec import (
    DEFAULT_MAX_NODES,
    NODE_CEILING,
    RoleViewSpecError,
    discover_specs,
    glob_match,
    load_spec_file,
    parse_spec,
    starter_dir,
)
from hypergumbo_core.yaml_catalogs import CatalogueError

STARTERS = ("onboarding", "refactor-impact", "feature-trace", "security-audit")


def _env(tmp_path: Path) -> dict[str, str]:
    return {"XDG_CONFIG_HOME": str(tmp_path / "cfg")}


def _channel(tmp_path: Path) -> Path:
    d = tmp_path / "cfg" / "hypergumbo" / "role_views.d"
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_every_starter_parses_and_is_discovered(tmp_path: Path) -> None:
    found = discover_specs(_env(tmp_path), tmp_path)
    assert set(STARTERS) <= set(found)
    for name in STARTERS:
        assert found[name].tier == "built-in"
        spec = load_spec_file(found[name].path)
        assert spec.name == name
        assert spec.population, f"{name} must say what it counts"
        assert spec.suppress.max_nodes <= NODE_CEILING


def test_seeded_starters_require_a_seed() -> None:
    by_name = {load_spec_file(p).name: load_spec_file(p)
               for p in starter_dir().glob("*.yaml")}
    assert by_name["refactor-impact"].seed == "required"
    assert by_name["refactor-impact"].landmarks.slice is not None
    assert by_name["refactor-impact"].landmarks.slice.direction == "reverse"
    assert by_name["feature-trace"].landmarks.slice is not None
    assert by_name["feature-trace"].landmarks.slice.direction == "forward"
    assert by_name["onboarding"].seed == "none"
    assert by_name["security-audit"].landmarks.io_boundaries


def test_defaults_for_a_minimal_spec() -> None:
    spec = parse_spec({"name": "tiny"}, "x.yaml")
    assert spec.title == "tiny"
    assert spec.seed == "none"
    assert spec.connect == "trails"
    assert spec.group_by == "package"
    assert spec.node_label == "name"
    assert spec.edge_label == "none"
    assert spec.suppress.hide_tests is True
    assert spec.suppress.max_nodes == DEFAULT_MAX_NODES
    assert spec.suppress.hide_below_centrality_percentile is None
    assert spec.landmarks.slice is None
    assert spec.select.edge_types == ()


def test_full_spec_round_trip() -> None:
    spec = parse_spec({
        "name": "full_one",
        "title": " Full ",
        "description": "d",
        "population": "p",
        "seed": "optional",
        "select": {"edge_types": ["calls"], "symbol_kinds": ["function"],
                   "tiers": ["first_party"], "access_modes": ["read"],
                   "languages": ["python"], "frameworks": ["flask"],
                   "path_globs": ["src/**"]},
        "landmarks": {"top_by_centrality": 5,
                      "entrypoint_roles": ["command"],
                      "always_include": {"path_globs": ["**/x.py"],
                                         "symbol_kinds": ["class"]},
                      "seeds": ["main"],
                      "slice": {"direction": "reverse", "max_hops": 2},
                      "io_boundaries": ["all"]},
        "suppress": {"hide_tests": False,
                     "hide_below_centrality_percentile": 0.5,
                     "hide_supply_chain_tiers": ["derived"],
                     "max_nodes": 7},
        "connect": "direct", "group_by": "file",
        "node_label": "name_and_io", "edge_label": "type_and_line",
    }, "full.yaml")
    assert spec.title == "Full"
    assert spec.landmarks.slice is not None
    assert spec.landmarks.slice.max_hops == 2
    assert len(spec.landmarks.io_boundaries) > 1
    assert "all" not in spec.landmarks.io_boundaries
    assert spec.suppress.hide_below_centrality_percentile == 0.5
    assert spec.suppress.max_nodes == 7
    assert spec.select.access_modes == ("read",)


def test_slice_defaults() -> None:
    spec = parse_spec({"name": "s", "seed": "required", "landmarks": {"slice": {}}},
                      "s.yaml")
    assert spec.landmarks.slice is not None
    assert spec.landmarks.slice.direction == "forward"
    assert spec.landmarks.slice.max_hops == 3


@pytest.mark.parametrize("doc, fragment", [
    ([], "must be a mapping"),
    ({"name": "a", "bogus": 1}, "unknown key 'bogus'"),
    ({}, "name must be a non-empty string"),
    ({"name": "has space"}, "letters, digits"),
    ({"name": "a", "seed": "sometimes"}, "seed must be one of"),
    ({"name": "a", "select": []}, "select must be a mapping"),
    ({"name": "a", "select": {"edge_types": "calls"}}, "list of strings"),
    ({"name": "a", "select": {"edge_types": ["telepathy"]}}, "'telepathy'"),
    ({"name": "a", "select": {"tiers": ["external"]}}, "'external'"),
    ({"name": "a", "landmarks": {"top_by_centrality": NODE_CEILING + 1}},
     "whole number"),
    ({"name": "a", "landmarks": {"top_by_centrality": True}}, "whole number"),
    ({"name": "a", "landmarks": {"always_include": {"x": 1}}}, "unknown key 'x'"),
    ({"name": "a", "landmarks": {"slice": {"max_hops": 2}}}, "seed must be"),
    ({"name": "a", "seed": "required", "landmarks": {"slice": {"max_hops": 99}}},
     "whole number"),
    ({"name": "a", "landmarks": {"io_boundaries": ["nowhere"]}}, "'nowhere'"),
    ({"name": "a", "suppress": {"hide_tests": "yes"}}, "true or false"),
    ({"name": "a", "suppress": {"hide_below_centrality_percentile": 1}},
     "up to (not including) 1"),
    ({"name": "a", "suppress": {"hide_below_centrality_percentile": True}},
     "up to (not including) 1"),
    ({"name": "a", "suppress": {"max_nodes": 0}}, "whole number"),
    ({"name": "a", "group_by": "colour"}, "group_by must be one of"),
])
def test_refusals_name_the_file(doc: object, fragment: str) -> None:
    with pytest.raises(RoleViewSpecError) as exc:
        parse_spec(doc, "bad.yaml")  # type: ignore[arg-type]
    assert str(exc.value).startswith("bad.yaml: ")
    assert fragment in str(exc.value)


def test_long_vocabulary_listing_is_cut() -> None:
    with pytest.raises(RoleViewSpecError) as exc:
        parse_spec({"name": "a", "select": {"symbol_kinds": ["nope"]}}, "k.yaml")
    assert " ..." in str(exc.value)


def test_error_is_a_catalogue_error() -> None:
    assert issubclass(RoleViewSpecError, CatalogueError)


@pytest.mark.parametrize("path, pattern, expected", [
    ("pkg/__init__.py", "**/__init__.py", True),
    ("__init__.py", "**/__init__.py", True),
    ("a/b/c.py", "a/**", True),
    ("b/c.py", "a/**", False),
    ("x.py", "*.rs", False),
])
def test_glob_match(path: str, pattern: str, expected: bool) -> None:
    assert glob_match(path, pattern) is expected


def test_user_channel_replaces_by_name(tmp_path: Path) -> None:
    (_channel(tmp_path) / "mine.yaml").write_text(
        "name: onboarding\ntitle: My onboarding\n", encoding="utf-8")
    found = discover_specs(_env(tmp_path), tmp_path)
    assert found["onboarding"].tier == "yours"
    assert load_spec_file(found["onboarding"].path).title == "My onboarding"
    assert found["security-audit"].tier == "built-in"


def test_duplicate_name_within_a_tier_is_refused(tmp_path: Path) -> None:
    d = _channel(tmp_path)
    (d / "a.yaml").write_text("name: twin\n", encoding="utf-8")
    (d / "b.yaml").write_text("name: twin\n", encoding="utf-8")
    with pytest.raises(RoleViewSpecError, match="also defined by"):
        discover_specs(_env(tmp_path), tmp_path)


def test_unparseable_file_is_refused_naming_it(tmp_path: Path) -> None:
    bad = _channel(tmp_path) / "bad.yaml"
    bad.write_text("name: [unclosed\n", encoding="utf-8")
    with pytest.raises(RoleViewSpecError, match="view spec"):
        load_spec_file(bad)


def test_in_repo_specs_are_not_read(tmp_path: Path) -> None:
    """ADR-0061: in-repo data loads only after an opt-in that does not exist yet."""
    repo = tmp_path / "repo" / ".hypergumbo" / "role_views.d"
    repo.mkdir(parents=True)
    (repo / "evil.yaml").write_text("name: from-the-repo\n", encoding="utf-8")
    assert "from-the-repo" not in discover_specs(_env(tmp_path), tmp_path)
