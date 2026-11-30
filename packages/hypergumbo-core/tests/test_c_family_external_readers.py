# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/taint.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/verify_claims.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_boundary.py
"""Every reader of a C / C++ call's headers reads them off the EDGE (INV-mujov, C4).

Since ruling C4 a C / C++ external is one node per (language, name)
(``c:external:0-0:read:external_symbol``), so the dst id's path slot no longer
carries the call site's headers. They stay on ``edge.dst_ref.module_path``
(the module-set handle, or the lone header), per call site. A reader that took
the module from the id's path slot would now see the ``external`` placeholder:
taint would refuse an ambiguous ``recv`` that only its header disambiguates,
the coverage gate would skip the call as unexaminable, and the untraced-module
list would name ``external`` instead of the header.

Each test pairs the merged shape (sentinel id + structured ref) with the shape
before the ruling (headers in the id) and asserts the SAME answer, and has the
control that a ref naming an unrelated header still refuses.
"""

from __future__ import annotations

from typing import Any, Optional

from hypergumbo_core.io_boundary import IoChain, load_catalog, untraced_modules
from hypergumbo_core.module_sets import module_slot
from hypergumbo_core.taint import find_source_callers, load_builtin_taint_catalog
from hypergumbo_core.verify_claims import _adjudicate_external_modules

_MERGED_READ = "c:external:0-0:read:external_symbol"
_MERGED_RECV = "c:external:0-0:recv:external_symbol"


def _edge(dst: str, module: Optional[str], name: str, lang: str = "c") -> dict[str, Any]:
    edge: dict[str, Any] = {
        "src": f"{lang}:src/a.{lang}:1-9:f:function", "dst": dst, "type": "calls",
        "is_resolved": False, "line": 3, "meta": {"callee_name": name},
    }
    if module is not None:
        edge["dst_ref"] = {"lang": lang, "module_path": module, "name": name}
    return edge


def _c_sources() -> tuple[list, frozenset[str]]:
    cat = load_builtin_taint_catalog()
    return list(cat.sources_for_language("c")), cat.ambiguous_names_for_language("c")


def _source_rows(edges: list[dict[str, Any]]) -> list[tuple[str, str]]:
    sources, ambiguous = _c_sources()
    return sorted({(s.module, s.name) for _src, _dst, s in
                   find_source_callers(edges, sources, ambiguous, "c")})


def test_taint_reads_an_ambiguous_calls_header_off_the_edge() -> None:
    """``recv`` is ambiguous in C: only the file's ``<sys/socket.h>`` makes it libc's."""
    handle = module_slot(["sys/socket.h", "stdio.h"])
    merged = _source_rows([_edge(_MERGED_RECV, handle, "recv")])
    before = _source_rows([_edge(f"c:{handle}:0-0:recv:external_symbol", handle, "recv")])
    assert merged == before == [("sys/socket", "recv")]


def test_taint_still_refuses_a_project_declared_recv() -> None:
    """Control: ``recv`` under ``"proj.h"`` is not libc's, merged node or not."""
    assert _source_rows([_edge(_MERGED_RECV, "proj.h", "recv")]) == []
    # And with no header at all, the ambiguous name is refused, as before.
    assert _source_rows([_edge(_MERGED_RECV, None, "recv")]) == []


def test_the_coverage_gate_expands_the_headers_on_the_edge() -> None:
    joined = ["string", "sys/socket.h", "ws2tcpip.h"]
    handle = module_slot(joined)
    catalogs = {"cpp": load_catalog("cpp")}
    merged = _adjudicate_external_modules(
        [_edge("cpp:external:0-0:zmq_peer_setup:external_symbol", handle,
               "zmq_peer_setup", "cpp")], catalogs,
    ).unknown
    before = _adjudicate_external_modules(
        [_edge(f"cpp:{handle}:0-0:zmq_peer_setup:external_symbol", handle,
               "zmq_peer_setup", "cpp")], catalogs,
    ).unknown
    assert merged == before == {"string", "sys/socket", "ws2tcpip"}


def test_the_coverage_gate_still_skips_a_call_with_no_module() -> None:
    """Control: no header and no ref is the placeholder residual, as before."""
    unknown = _adjudicate_external_modules(
        [_edge("cpp:external:0-0:zmq_peer_setup:external_symbol", None,
               "zmq_peer_setup", "cpp")], {"cpp": load_catalog("cpp")},
    ).unknown
    assert unknown == set()


def _chain(dst: str, module: str) -> IoChain:
    return IoChain(
        boundary="external_potential", primitive=f"{module}.read",
        io_edge_src="c:c/proj.c:2-2:from_proj:function", io_edge_dst=dst,
        io_module=module,
    )


def test_untraced_modules_name_the_header_the_call_stated() -> None:
    merged = untraced_modules([_chain(_MERGED_READ, "proj.h")])
    before = untraced_modules([_chain("c:proj.h:0-0:read:external_symbol", "proj.h")])
    assert merged == before
    assert merged["unknown"] == ["proj.h"]
