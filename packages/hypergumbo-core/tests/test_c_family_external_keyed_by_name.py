# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/ir.py
"""A C / C++ external is keyed by (language, name), not by its call site's headers.

THE DEFECT (INV-mujov, owner ruling C4 of 2026-11-29). The c and cpp analyzers
stamp an unresolved call's module slot with every header the calling FILE can
see (a ``module-set-`` handle for two or more): "this call could come from any
of these". That is a fact of the CALL SITE. Boundary synthesis keyed the
external stand-in on it, so ``fopen`` reached from three files with three
include lists was three nodes with three stable ids, and adding an unrelated
``#include`` to a file moved the id of every library function it calls.

THE RULE. An external reached only by C / C++ call-family edges (``calls``,
``instantiates``) is keyed by (language, ``external``, name): the node the
``external`` sentinel already names, so a name that had a sentinel node keeps
its stable id. The headers stay on each edge's ``dst_ref`` (ADR-0037's
structured target), per call site, which is where every consumer reads them.

WHAT STAYS. An ``imports`` edge names the header itself and a
``module_attr_ref`` names its namespace: both are the target's own identity,
untouched. Other languages' module slots name the target and are untouched.

ONE CALL SITE, ONE ANSWER. Two calls from one caller to one name that state
different headers (``close(fd)`` beside ``msg.close()``) used to reach two
nodes; on one node they are still two edges, because the remap folds only
edges that stated the same module. Folding them would keep one site's headers
and method/superseded marks for both, by encounter order.
"""

from __future__ import annotations

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.ir import (
    Edge,
    ExternalRef,
    _canonical_external_stable_id,
    apply_external_id_remap,
    create_boundary_nodes,
    target_module_slot,
)
from hypergumbo_core.module_sets import module_slot

_RUN = "uuid:test"


def _call(lang: str, caller: str, name: str, hint: str, line: int = 2, **kw) -> Edge:
    return make_unresolved_edge(lang, caller, name, line, lang, _RUN, module_hint=hint, **kw)


def _synth(edges: list[Edge]) -> tuple[dict[str, str], list[Edge], dict[str, str]]:
    """``(stable id by TARGET node id, remapped edges, id_remap)``.

    The callers here have no Symbol either, so they get boundary nodes too;
    only the nodes the edges point AT are the subject.
    """
    nodes, remap = create_boundary_nodes([], edges)
    out = apply_external_id_remap(edges, remap)
    targets = {e.dst for e in out}
    return {n.id: n.stable_id for n in nodes if n.id in targets}, out, remap


def test_three_include_sets_give_one_cpp_external() -> None:
    hints = ["cstdio", module_slot(["cstdio", "cstring"]),
             module_slot(["cstdio", "cstdlib", "cstring"])]
    edges = [
        _call("cpp", f"cpp:{f}.cpp:2-2:{f}:function", "fopen", hint)
        for f, hint in zip("abc", hints, strict=True)
    ]
    nodes, out, _ = _synth(edges)
    assert list(nodes) == ["cpp:external:0-0:fopen:external_symbol"]
    # The id a sentinel-moduled `fopen` call already had: no new identity.
    assert nodes["cpp:external:0-0:fopen:external_symbol"] == (
        _canonical_external_stable_id("cpp", "external", "fopen")
    )
    assert {e.dst for e in out} == {"cpp:external:0-0:fopen:external_symbol"}
    # Each call still says which headers ITS file could see.
    assert [e.dst_ref.module_path for e in out] == hints
    assert all(e.dst_ref.lang == "cpp" and e.dst_ref.name == "fopen" for e in out)


def test_c_ambiguous_call_with_different_headers_gives_one_external() -> None:
    edges = [
        _call("c", "c:sys.c:3-3:from_sys:function", "read", module_slot(["unistd.h", "stdio.h"])),
        _call("c", "c:proj.c:2-2:from_proj:function", "read", "proj.h"),
        _call("c", "c:sys2.c:2-2:also_sys:function", "read", "unistd.h"),
    ]
    nodes, out, _ = _synth(edges)
    assert list(nodes) == ["c:external:0-0:read:external_symbol"]
    assert sorted(e.dst_ref.module_path for e in out) == sorted(
        [module_slot(["unistd.h", "stdio.h"]), "proj.h", "unistd.h"]
    )


def test_instantiates_is_a_call_family_edge_too() -> None:
    edges = [
        _call("cpp", "cpp:a.cpp:2-2:a:function", "Buffer", "a.hpp", instantiates=True),
        _call("cpp", "cpp:b.cpp:2-2:b:function", "Buffer", "b.hpp", instantiates=True),
    ]
    nodes, _, _ = _synth(edges)
    assert list(nodes) == ["cpp:external:0-0:Buffer:external_symbol"]


def test_a_header_import_and_a_namespace_reference_keep_their_identity() -> None:
    """Control: the slot of these NAMES the target, so it stays in the key."""
    imp = Edge.create(
        src="cpp:a.cpp:1-1:file:file", dst="cpp:<cstdio>:0-0:header:unresolved",
        edge_type="imports", line=1, origin="cpp", origin_run_id=_RUN,
        evidence_type="include_directive",
    )
    imp.dst_ref = ExternalRef(lang="cpp", module_path="<cstdio>", name="header")
    attr = Edge.create(
        src="cpp:a.cpp:1-1:file:file", dst="cpp:std:0-0:size_type:unresolved",
        edge_type="module_attr_ref", line=3, origin="cpp", origin_run_id=_RUN,
        evidence_type="module_attribute_reference",
    )
    attr.dst_ref = ExternalRef(lang="cpp", module_path="std", name="size_type")
    nodes, _, _ = _synth([imp, attr])
    assert sorted(nodes) == [
        "cpp:<cstdio>:0-0:header:external_symbol",
        "cpp:std:0-0:size_type:external_symbol",
    ]
    assert nodes["cpp:std:0-0:size_type:external_symbol"] == (
        _canonical_external_stable_id("cpp", "std", "size_type")
    )


def test_a_name_also_reached_by_a_non_call_keeps_its_module() -> None:
    """One non-call reference stating the module makes the slot the target's."""
    call = _call("cpp", "cpp:a.cpp:2-2:a:function", "npos", "std")
    attr = Edge.create(
        src="cpp:a.cpp:1-1:file:file", dst="cpp:std:0-0:npos:unresolved",
        edge_type="module_attr_ref", line=3, origin="cpp", origin_run_id=_RUN,
        evidence_type="module_attribute_reference",
    )
    nodes, _, _ = _synth([call, attr])
    assert list(nodes) == ["cpp:std:0-0:npos:external_symbol"]


def test_other_languages_keep_the_module_in_the_key() -> None:
    """Control: a python / rust module slot names where the target is defined."""
    edges = [
        _call("python", "python:a.py:1-2:f:function", "urlopen", "urllib.request"),
        _call("python", "python:b.py:1-2:g:function", "urlopen", "urllib.parse"),
        _call("cuda", "cuda:k.cu:1-2:k:function", "fopen", "cstdio"),
    ]
    nodes, _, _ = _synth(edges)
    assert sorted(nodes) == [
        "cuda:cstdio:0-0:fopen:external_symbol",
        "python:urllib.parse:0-0:urlopen:external_symbol",
        "python:urllib.request:0-0:urlopen:external_symbol",
    ]


def test_one_caller_stating_two_homes_keeps_two_edges() -> None:
    """``close(fd)`` under <unistd.h> and ``msg.close()`` from one caller."""
    caller = "cpp:e.cpp:10-30:E..~E:method"
    plain = _call("cpp", caller, "close", module_slot(["unistd.h", "msg.hpp"]), line=12)
    method = _call("cpp", caller, "close", "external", line=20, call_construct="method",
                   receiver_type_hint="msg_t")
    nodes, out, _ = _synth([method, plain])
    assert list(nodes) == ["cpp:external:0-0:close:external_symbol"]
    assert len(out) == 2
    by_line = {e.line: e for e in out}
    assert by_line[12].dst_ref is not None
    assert by_line[12].dst_ref.module_path == module_slot(["unistd.h", "msg.hpp"])
    assert "call_construct" not in (by_line[12].meta or {})
    assert by_line[20].dst_ref is None
    assert (by_line[20].meta or {})["call_construct"] == "method"
    assert {e.dst for e in out} == {"cpp:external:0-0:close:external_symbol"}


def test_two_sites_stating_one_home_still_fold() -> None:
    """Control: the fold itself is kept; only differing homes stay apart."""
    caller = "cpp:e.cpp:10-30:f:function"
    first = _call("cpp", caller, "fopen", "cstdio", line=12)
    second = Edge.create(
        src=caller, dst="cpp:cstdio:0-0:fopen:function", edge_type="calls",
        line=14, origin="cpp", origin_run_id=_RUN, evidence_type="ast_call_direct",
    )
    _, out, _ = _synth([first, second])
    (kept,) = out
    assert kept.meta["call_lines"] == [12, 14]


def test_target_module_slot_prefers_the_structured_ref() -> None:
    dst = "cpp:external:0-0:fopen:external_symbol"
    assert target_module_slot(dst, {"lang": "cpp", "module_path": "cstdio", "name": "fopen"}) == "cstdio"
    assert target_module_slot(dst, ExternalRef(lang="cpp", module_path="cstdio", name="fopen")) == "cstdio"
    assert target_module_slot("python:os:0-0:getcwd:external_symbol", None) == "os"
    # A ref that states no module abstains: the id's slot answers.
    assert target_module_slot("rust:std::fs:0-0:read:external_symbol",
                              {"lang": "rust", "module_path": "", "name": "read"}) == "std::fs"
