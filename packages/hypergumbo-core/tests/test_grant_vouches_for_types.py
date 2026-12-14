# SPDX-License-Identifier: AGPL-3.0-or-later
"""A completeness grant vouches for the types its module defines, never for a
child module (ADR-0016 §7, owner ruling 2026-11-04; WI-zihuh).

The question, for a slot no grant names exactly: is its head granted, and is
the rest a TYPE defined there? Answered only where the answer is known:
(1) the producer's ``slot_type_owner`` stamp (scip-python, from its
descriptors), (2) Go's spelling (``/`` child package, ``.`` exported member),
otherwise (4) exact match, as before. A wrong "type" answer would turn a call
into an unaudited child module into an examined negative, so every case where
the answer is not known is pinned to the exact rule here too.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_boundary.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/verify_claims.py
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
import yaml

from hypergumbo_core.io_boundary import (
    IoBoundaryCatalog,
    compute_boundary_map,
    unenumerated_disjuncts,
)
from hypergumbo_core.verify_claims import compute_boundary_coverage, load_bearing_grants


def _catalog(language: str, *granted: str, types_read: bool = True) -> IoBoundaryCatalog:
    """Grants whose authors read the modules' types (``types_read``), unless
    *types_read* is False."""
    return IoBoundaryCatalog(
        language=language, primitives=[],
        module_completeness=dict.fromkeys(granted, "2026-12-14"),
        module_types_read=dict.fromkeys(granted, "2026-12-14") if types_read else {},
    )


PY = _catalog("python", "io", "datetime", "os", "coverage.control")
GO = _catalog("go", "os", "net/http", "gopkg.in/yaml")
RUST = _catalog("rust", "std::collections")


class TestTheProducersStamp:
    @pytest.mark.parametrize(("slot", "owner"), [
        ("io.TextIOWrapper", "io"),
        ("coverage.control.Coverage", "coverage.control"),
        ("io.TextIOWrapper.Inner", "io"),  # a nested type: still defined in io's source
    ])
    def test_a_type_at_a_granted_owner_passes(self, slot: str, owner: str) -> None:
        assert PY.module_io_is_enumerated(slot, type_owner=owner)
        assert PY.vouching_grant(slot, type_owner=owner) == owner

    def test_rust_paths_join_with_a_double_colon(self) -> None:
        slot = "std::collections::HashMap"
        assert RUST.module_io_is_enumerated(slot, type_owner="std::collections")
        assert not RUST.module_io_is_enumerated(slot)

    @pytest.mark.parametrize(("slot", "owner"), [
        ("io.TextIOWrapper", "socket"),        # the owner is not granted
        ("iox.TextIOWrapper", "io"),           # the stamp does not prefix the slot
        ("ioTextIOWrapper", "io"),             # no separator after the owner
        ("io.", "io"),                         # no name after it
        ("io/x.Y", "io"),                      # a path, not a member
        ("coverage.Coverage", "coverage"),     # the grant is on coverage.control
    ])
    def test_a_stamp_that_does_not_fit_vouches_for_nothing(self, slot: str, owner: str) -> None:
        assert not PY.module_io_is_enumerated(slot, type_owner=owner)
        assert PY.vouching_grant(slot, type_owner=owner) is None

    def test_without_a_stamp_python_stays_exact(self) -> None:
        """INV-hotib: ``datetime`` does not vouch for ``datetime.timezone``
        when nothing says it is a type, and ``os`` never for ``os.path``."""
        assert not PY.module_io_is_enumerated("datetime.timezone")
        assert not PY.module_io_is_enumerated("os.path")
        assert PY.module_io_is_enumerated("datetime")
        assert PY.vouching_grant("datetime") == "datetime"
        assert PY.vouching_grant("") is None


def test_a_grant_not_yet_re_read_for_its_types_vouches_for_its_name_alone() -> None:
    """A grant made before the ruling audited the module's functions; until
    it is re-read and says ``types_read``, its types are not vouched for."""
    old = _catalog("python", "io", types_read=False)
    assert old.module_io_is_enumerated("io")
    assert not old.module_io_is_enumerated("io.TextIOWrapper", type_owner="io")
    assert not _catalog("go", "os", types_read=False).module_io_is_enumerated("os.File")


class TestTheMarkerInYaml:
    def _load(self, row: str) -> IoBoundaryCatalog:
        return IoBoundaryCatalog._from_dict({"language": "python", "status": "in_progress",
                                             "module_completeness": [yaml.safe_load(row)]})

    def test_it_is_read_and_merged(self) -> None:
        child = self._load("{module: io, completeness: complete, retrieved: '2026-01-01', "
                           "types_read: '2026-12-14'}")
        assert child.module_types_read == {"io": "2026-12-14"}
        assert child.module_io_is_enumerated("io.TextIOWrapper", type_owner="io")
        merged = _catalog("python", types_read=False).merge(child)
        assert merged.module_io_is_enumerated("io.TextIOWrapper", type_owner="io")

    def test_without_a_date_it_is_refused(self) -> None:
        with pytest.raises(ValueError, match=r"types_read:.. must be the ISO date"):
            self._load("{module: io, completeness: complete, retrieved: '2026-01-01', "
                       "types_read: ''}")


class TestGoSpelling:
    @pytest.mark.parametrize(("slot", "grant"), [
        ("os.File", "os"),
        ("net/http.Client", "net/http"),
    ])
    def test_an_exported_member_is_a_type_at_its_package(self, slot: str, grant: str) -> None:
        assert GO.vouching_grant(slot) == grant

    @pytest.mark.parametrize("slot", [
        "os/exec",            # a child package of the granted os
        "os/exec.Cmd",        # a member of an ungranted child package
        "gopkg.in/yaml.v3",   # a dotted package path, not a member
        "os.file",            # unexported: no other package calls on it
        ".File",
    ])
    def test_a_package_or_an_unexported_name_is_not(self, slot: str) -> None:
        assert not GO.module_io_is_enumerated(slot)

    def test_the_spelling_rule_is_go_s_alone(self) -> None:
        assert not PY.module_io_is_enumerated("os.File")


def test_a_disjunction_is_never_read_as_a_type() -> None:
    """A multi-module slot lists candidate modules: a stamp beside it is not
    about any one of them."""
    slot = unenumerated_disjuncts(PY, "io.TextIOWrapper,json", type_owner="io")
    assert not slot.all_enumerated
    assert [s[-1] for s in slot.unenumerated] == ["io.TextIOWrapper", "json"]
    assert unenumerated_disjuncts(PY, "io.TextIOWrapper", type_owner="io").all_enumerated


def _edge(dst: str, **meta: Any) -> dict[str, Any]:
    edge: dict[str, Any] = {"src": "python:app.py:1-5:handler:function", "dst": dst,
                            "type": "calls"}
    if meta:
        edge["meta"] = meta
    return edge


class TestTheCoverageGate:
    def test_a_stamped_type_slot_is_an_examined_negative(self) -> None:
        edges = [_edge("python:io.TextIOWrapper:0-0:reconfigure:external_symbol",
                       slot_type_owner="io")]
        coverage = compute_boundary_coverage(edges, {"python"}, {"python": PY})
        assert coverage.complete is True, coverage.reason
        assert load_bearing_grants(edges, {"python": PY}) == {"python": ["io"]}

    def test_the_same_slot_unstamped_withholds(self) -> None:
        edges = [_edge("python:io.TextIOWrapper:0-0:reconfigure:external_symbol")]
        coverage = compute_boundary_coverage(edges, {"python"}, {"python": PY})
        assert coverage.complete is False
        assert "io.TextIOWrapper" in coverage.reason

    def test_go_needs_no_stamp(self) -> None:
        edges = [{"src": "go:main.go:1-5:main:function",
                  "dst": "go:os.File:0-0:Sync:external_symbol", "type": "calls"}]
        coverage = compute_boundary_coverage(edges, {"go"}, {"go": GO})
        assert coverage.complete is True, coverage.reason


def test_io_boundaries_external_potential_follows_the_same_rule() -> None:
    """F3 Filter 2 asks the same predicate: a stamped type slot under a
    granted owner leaves ``external_potential``; unstamped, it stays."""
    dst = "python:io.TextIOWrapper:0-0:reconfigure:external_symbol"
    nodes = {dst: {"id": dst, "name": "reconfigure", "kind": "external_symbol",
                   "language": "python", "path": "<external>",
                   "meta": {"external_boundary": True},
                   "supply_chain": {"tier": 3, "tier_name": "external_dep"}}}

    def potential(meta: dict[str, Any] | None) -> list[str]:
        edge = _Edge(src="python:app.py:1-5:handler:function", dst=dst, meta=meta)
        bmap = compute_boundary_map([edge], {"python": PY}, nodes_by_id=nodes)
        entry = bmap.entries.get("external_potential")
        return [] if entry is None else [chain.primitive for chain in entry.chains]

    assert potential(None) == ["io.TextIOWrapper.reconfigure"]
    assert potential({"slot_type_owner": "io"}) == []


@dataclass
class _Edge:
    src: str
    dst: str
    edge_type: str = "calls"
    meta: dict[str, Any] | None = None
    is_resolved: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
