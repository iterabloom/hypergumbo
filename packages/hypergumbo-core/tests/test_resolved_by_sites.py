# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the static check of the resolution mark (audit 0030, WI-hirol)."""

from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.resolved_by_sites import (
    BASELINE_PATH,
    NAME_SITES_BASELINE_PATH,
    UnmarkedSite,
    baseline_document,
    by_name_site_counts,
    compare_to_baseline,
    load_baseline,
    name_sites_document,
    old_spelling_counts,
    scan_name_sites,
    scan_tree,
    unmarked_sites,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HEAD = "from hypergumbo_core.ir import Edge\n"
_RESOLVER_HEAD = "from hypergumbo_core.symbol_resolution import NameResolver\n"


def _unmarked(body: str) -> list[UnmarkedSite]:
    return unmarked_sites(_HEAD + body, "pkg/src/a.py")


# --- every call-family creation site passes the mark ---------------------------


def test_a_calls_site_without_the_mark_is_listed() -> None:
    (site,) = _unmarked('Edge.create(src="a", dst="b", edge_type="calls", line=1)\n')
    assert site == UnmarkedSite("pkg/src/a.py", 2, "calls")
    assert site.render() == "pkg/src/a.py:2: calls edge created without resolved_by="


def test_a_constructor_site_and_a_positional_edge_type_are_judged() -> None:
    assert [s.edge_type for s in _unmarked(
        'Edge.create(src="a", dst="b", edge_type="instantiates", line=1)\n'
        'Edge.create("a", "b", "calls", 1)\n'
        'Edge(id="i", src="a", dst="b", edge_type="calls", line=1)\n'
    )] == ["instantiates", "calls", "calls"]


def test_a_conditional_between_literals_is_judged_by_its_call_family_branch() -> None:
    (site,) = _unmarked(
        'Edge.create(src="a", dst="b", line=1,\n'
        '            edge_type="instantiates" if ctor else "references")\n'
    )
    assert site.edge_type == "instantiates"


def test_what_is_not_judged() -> None:
    assert _unmarked(
        # the mark is passed (its value is Edge.create's business)
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, resolved_by=by)\n'
        # the edge leaves the repository by construction
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, is_resolved=False)\n'
        # another edge type
        'Edge.create(src="a", dst="b", edge_type="imports", line=1)\n'
        # an edge type that is not a literal: the census judges those at run time
        'Edge.create(src="a", dst="b", edge_type=kind, line=1)\n'
        'Edge.create(src="a", dst="b", edge_type="calls" if x else kind, line=1)\n'
        # not an Edge
        'Symbol.create(src="a", dst="b", edge_type="calls", line=1)\n'
        'run.create(edge_type="calls")\n'
    ) == []


def test_a_computed_is_resolved_does_not_exempt_a_site() -> None:
    assert len(_unmarked(
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, is_resolved=found)\n'
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, is_resolved=True)\n'
    )) == 2


def test_an_unresolved_claim_does_not_exempt_a_site_whose_target_is_a_symbol() -> None:
    """``is_resolved=False`` is the producer's claim, and finalize overrules it
    when the destination is a node of the repository. A destination written
    as ``<symbol>.id`` is one: three linker sites said False for such a target
    and published 565 resolved, unmarked edges on one repository."""
    assert len(_unmarked(
        'Edge.create(src="a", dst=c_sym.id, edge_type="calls", line=1, is_resolved=False)\n'
        'Edge.create(src="a", dst=best.candidate.id, edge_type="calls", line=1,\n'
        '            is_resolved=False)\n'
    )) == 2
    # A placeholder id, in a variable or spelled out, still leaves the repository.
    assert _unmarked(
        'Edge.create(src="a", dst=dst_id, edge_type="calls", line=1, is_resolved=False)\n'
        'Edge.create(src="a", dst=f"x:{m}:0-0:{n}:unresolved", edge_type="calls",\n'
        '            line=1, is_resolved=False)\n'
    ) == []


# --- the older spellings are counted where they are written --------------------


def test_the_three_written_forms_are_counted() -> None:
    assert old_spelling_counts(
        'report(resolution_quality="recovery")\n'
        'meta = {"call_construct": "method", "resolution_quality": "typed_receiver"}\n'
        'meta["receiver"] = "typed_var"\n'
        'meta["resolution_quality"] = "ambiguous" if tie else "typed"\n'
    ) == {
        "resolution_quality=recovery": 1,
        "resolution_quality=typed_receiver": 1,
        "receiver=typed_var": 1,
        "resolution_quality=ambiguous": 1,
        "resolution_quality=typed": 1,
    }


def test_prose_and_values_that_do_not_fold_are_not_counted() -> None:
    assert old_spelling_counts(
        '"""A docstring that says resolution_quality="typed" and "receiver": "self"."""\n'
        '# resolution_quality="recovery" in a comment\n'
        'Edge.create(evidence_type="ast_call")\n'           # an evidence type is not counted
        'meta = {"receiver": "field_chain"}\n'              # expression shape stays
        'meta["resolution_quality"] = "accessor_name"\n'    # ADR-0053 stays
        'meta["resolution_quality"] = computed\n'           # not a literal
        'other[index] = "typed"\n'                          # not the key
        'f(**{1: "typed"})\n'                               # not a string key
    ) == {}


# --- a bind by run-wide name is counted -----------------------------------------


def test_a_name_mark_is_counted_where_it_is_written() -> None:
    assert by_name_site_counts(
        "Edge.create(resolved_by=resolved_by.NAME)\n"
        "_by = resolved_by.SAME_FILE if local else resolved_by.NAME\n"
        "def f():\n"
        "    return found, resolved_by.NAME\n"
        "emit(table, edges, resolved_by.NAME)\n"
    ) == {"name_mark": 4}


def test_a_name_mark_that_is_only_read_is_not_counted() -> None:
    assert by_name_site_counts(
        '"""Prose that says resolved_by.NAME."""\n'
        "# resolved_by.NAME in a comment\n"
        "GUESSES = {resolved_by.NAME: False}\n"                 # a table keyed by the mark
        "if mark == resolved_by.NAME:\n    pass\n"              # a comparison
        "if mark in (resolved_by.NAME, resolved_by.IMPORT):\n    pass\n"
        "resolved_by.IMPORT\n"                                  # another mark
        "other.NAME\n"                                          # another module's NAME
    ) == {}


def test_a_lookup_given_the_name_alone_is_counted() -> None:
    assert by_name_site_counts(
        _RESOLVER_HEAD
        + "resolver.lookup(name)\n"
        + "own_package.lookup(name, allow_suffix=False)\n"
        + "resolver.lookup(name, caller_path=path)\n"            # the caller's file
        + "resolver.lookup(name, path_hint=hint)\n"              # an import
        + "resolver.lookup(name, path_hints=hints)\n"
        + "resolver.lookup(module, name)\n"                      # the module-keyed lookup
        + "resolver.find(name)\n"
        + "lookup(name)\n"
    ) == {"plain_lookup": 2}


def test_a_lookup_counts_only_in_a_file_that_imports_a_shared_resolver() -> None:
    assert by_name_site_counts("catalog.lookup(name)\n") == {}
    assert by_name_site_counts("from a import b\ncatalog.lookup(name)\n") == {}
    assert by_name_site_counts(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from hypergumbo_core.symbol_resolution import ListNameResolver\n"
        "scope.lookup(name)\n"
    ) == {"plain_lookup": 1}


def test_both_counts_of_one_file() -> None:
    assert by_name_site_counts(
        _RESOLVER_HEAD + "hit = resolver.lookup(name)\nmark = resolved_by.NAME\n"
    ) == {"name_mark": 1, "plain_lookup": 1}


# --- the pins ------------------------------------------------------------------


def test_a_pin_may_only_be_met() -> None:
    pinned = {"a.py": {"receiver=self": 2}, "gone.py": {"receiver=self": 1}}
    current = {"a.py": {"receiver=self": 3}, "new.py": {"resolution_quality=typed": 1}}
    grown, shrunk = compare_to_baseline(current, pinned)
    assert grown == [
        "a.py: receiver=self is written 3 time(s), pinned at 2",
        "new.py: resolution_quality=typed is written 1 time(s), pinned at 0",
    ]
    assert shrunk == ["gone.py: receiver=self is written 0 time(s), pinned at 1"]
    assert compare_to_baseline(pinned, pinned) == ([], [])


def test_baseline_round_trip(tmp_path: Path) -> None:
    assert load_baseline(tmp_path) == {}
    (tmp_path / ".ci").mkdir()
    current = {"a.py": {"receiver=self": 2}}
    (tmp_path / BASELINE_PATH).write_text(baseline_document(current))
    assert load_baseline(tmp_path) == current
    assert "may only go down" in json.loads((tmp_path / BASELINE_PATH).read_text())["description"]


def test_scan_tree_reads_package_sources_only(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "p" / "src" / "p"
    src.mkdir(parents=True)
    (src / "a.py").write_text(
        _HEAD + 'Edge.create(src="a", dst="b", edge_type="calls", line=1,\n'
                '            meta={"resolution_quality": "typed"})\n'
    )
    (src / "clean.py").write_text("x = 1\n")
    tests = tmp_path / "packages" / "p" / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text(_HEAD + 'Edge.create("a", "b", "calls", 1)\n')
    unmarked, old = scan_tree(tmp_path)
    assert [s.render() for s in unmarked] == [
        "packages/p/src/p/a.py:2: calls edge created without resolved_by=",
    ]
    assert old == {"packages/p/src/p/a.py": {"resolution_quality=typed": 1}}


def test_name_sites_round_trip_and_scan(tmp_path: Path) -> None:
    src = tmp_path / "packages" / "p" / "src" / "p"
    src.mkdir(parents=True)
    (src / "a.py").write_text(_RESOLVER_HEAD + "resolver.lookup(name)\nmark = resolved_by.NAME\n")
    (src / "clean.py").write_text("x = 1\n")
    tests = tmp_path / "packages" / "p" / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("mark = resolved_by.NAME\n")
    current = scan_name_sites(tmp_path)
    assert current == {"packages/p/src/p/a.py": {"name_mark": 1, "plain_lookup": 1}}
    assert load_baseline(tmp_path, NAME_SITES_BASELINE_PATH) == {}
    (tmp_path / ".ci").mkdir()
    (tmp_path / NAME_SITES_BASELINE_PATH).write_text(name_sites_document(current))
    assert load_baseline(tmp_path, NAME_SITES_BASELINE_PATH) == current
    assert "may only go down" in json.loads(
        (tmp_path / NAME_SITES_BASELINE_PATH).read_text())["description"]
    assert load_baseline(tmp_path) == {}


def test_live_tree_is_clean() -> None:
    """The gate: every call-family creation site is marked, and no old spelling moved off its pin."""
    unmarked, current = scan_tree(_REPO_ROOT)
    assert not unmarked, (
        "call-family edges created without resolved_by= (hypergumbo_core.resolved_by "
        "says which value to pass):\n" + "\n".join(s.render() for s in unmarked)
    )
    grown, shrunk = compare_to_baseline(current, load_baseline(_REPO_ROOT))
    assert not grown, (
        "an old spelling of 'how a call target was chosen' gained a producer; pass "
        "resolved_by instead (docs/audits/0030-call-target-resolution.md):\n" + "\n".join(grown)
    )
    assert not shrunk, (
        "an old spelling lost a producer; lower its pin with "
        "scripts/check-resolved-by-sites --update-baseline:\n" + "\n".join(shrunk)
    )


def test_live_tree_binds_by_name_only_where_pinned() -> None:
    """The gate: no source file binds by run-wide name in more places than its pin."""
    grown, shrunk = compare_to_baseline(
        scan_name_sites(_REPO_ROOT), load_baseline(_REPO_ROOT, NAME_SITES_BASELINE_PATH),
    )
    assert not grown, (
        "a bind by run-wide name was added (ADR-0064: unresolved beats a guess). Give the "
        "lookup the caller's file or its imports, or leave the call unresolved:\n"
        + "\n".join(grown)
    )
    assert not shrunk, (
        "a bind by run-wide name was removed; lower its pin with "
        "scripts/check-resolved-by-sites --update-baseline:\n" + "\n".join(shrunk)
    )
