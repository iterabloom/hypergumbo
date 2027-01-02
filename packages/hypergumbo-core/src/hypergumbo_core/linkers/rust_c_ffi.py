# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: C/C++ calls to Rust functions exported with C linkage, and back.

This linker creates ``calls`` edges (``meta.bridge_kind="ffi"``, evidence
``rust_c_ffi_call``) across the C-ABI boundary between C/C++ and Rust, from the
facts the analyzers already record. It reads no source file.

C/C++ to Rust
-------------
A Rust function is reachable from C by a fixed symbol name only when it is
exported unmangled. The Rust analyzer records the attributes in
``meta["annotations"]``, and the exported name is:

- ``#[no_mangle]`` / ``#[unsafe(no_mangle)]``: the function's own name (for a
  function in an ``impl`` block, its last path segment: the symbol is
  ``neqo_x``, not ``Type::neqo_x``);
- ``#[export_name = "x"]`` / ``#[unsafe(export_name = "x")]``: ``x``.

A function with neither is mangled and is never a target, whatever its ABI.
One under ``#[cfg(test)]`` exists only in test builds and is not a target.

The C/C++ side usually has no declaration in the tree: the header that declares
the Rust functions is generated at build time (cbindgen), so the C++ call is an
unresolved stub to a bare name (``cpp:external:0-0:neqo_http3conn_close:...``).
A stub joins the Rust function exported under exactly its callee name when:

- it is a plain call by bare name: no ``qualifier`` (``ns::f()`` names some
  other ``f``), not a member call (``call_construct="method"`` or a receiver),
  no ``candidates`` (an overload tie among in-tree definitions);
- no C/C++ function or method of that name is DEFINED in the tree (a prototype
  is not a definition): with an in-tree definition the call is that one's;
- exactly one Rust function exports the name, or every exporter is a
  ``#[cfg]``-gated twin in one file (see below);
- the name is not a C standard library / POSIX function the C I/O catalogue
  (``io_primitives/c.yaml``: its rows and its ``ambiguous_names``) names.
  ``close(fd)`` is libc's: a Rust ``#[no_mangle] fn close`` would interpose
  it only in a binary that links that crate, which the linker cannot see, so
  the join is refused. The same refusal applies in the Rust-to-C direction.

A C prototype (``modifiers=["declaration"]``, which the C analyzer emits only
when nothing defines the name) that a C call binds to is the other shape of the
same join: the caller of the prototype joins the Rust export of that name.
(The C++ analyzer emits no symbol for a prototype, so its calls arrive as
stubs.)

cfg-gated twins. Two exporters of one name in one file, each under a
``#[cfg(...)]``, are the per-platform alternatives of one function: exactly one
is compiled in any build, so the call reaches one of them, and the linker
cannot evaluate the cfg. The call joins EACH twin at ``confidence=0.5`` with
``disambiguation_fallback=True`` (INV-zuhub's contract), so a consumer can drop
them. Any other pair of exporters of one name (different files, or one without
a cfg) is a duplicate symbol at link time or two crates linked into different
binaries, and is not joined.

Rust to C/C++
-------------
A Rust call to a function declared in an ``extern "C" { fn f(); }`` block binds,
in the Rust analyzer, to the declaration (``meta["ffi_import"]``). The caller
joins the C/C++ definition of the name the block links to
(``ffi_import["foreign_name"]`` from ``#[link_name]``, else the declared name)
when that definition has C linkage: ``meta["c_linkage"]``, which the C and C++
analyzers write (a non-static C function; a C++ function under ``extern "C"``).
Exactly one such definition, no Rust exporter of the same name, and a name the
C catalogue does not hold as libc / POSIX, or no join.
A block whose ABI is not ``C`` / ``C-unwind``, a ``wasm_bindgen`` import
(``js_namespace`` / ``js_module`` keys, or any ``wasm_bindgen`` attribute in the
file) is a JavaScript or other-ABI import and is skipped.

Limits
------
- The linker cannot know which binary a crate is linked into: a C++ call and a
  Rust export of one name in two programs of one repository would be joined.
- A bare call inside a member function to a member inherited from a base class
  declared outside the tree (its declaration has no symbol) is a stub of the
  same shape; it is joined only if a Rust function exports that member's name.
- A namespace-qualified call to a function a generated header declares inside a
  namespace (cbindgen ``namespaces``) is skipped, not joined.

Dataflow: ``data_direction="src_to_dst"`` (the caller passes arguments), as on
the other bridge linkers. The unresolved stub is kept; the new edge names it in
``derived_from``.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .. import resolved_by
from ..ir import AnalysisRun, Edge, PASS_VERSION, Symbol, callee_name_of, make_pass_id
from ..type_backends import producers_of
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)

PASS_ID = make_pass_id("rust-c-ffi-linker")

_C_LANGUAGES = ("c", "cpp")
_CALLABLE_KINDS = ("function", "method")
#: ``#[export_name = "x"]`` as the Rust analyzer's attribute parser keeps it:
#: the whole text, with no parenthesis, is the annotation's ``name``.
_EXPORT_NAME = re.compile(r'export_name\s*=\s*"([^"]+)"')
#: The ABIs whose extern-block declarations link to a C symbol of that name.
_C_ABIS = frozenset({"C", "C-unwind"})

#: Emits one bridge edge: (consumed edge, destination, is a cfg twin).
_Emit = Callable[[Edge, Symbol, bool], None]

_CONFIDENCE = 0.85
_TWIN_CONFIDENCE = 0.5


def _short_name(name: str) -> str:
    """The last path segment: ``S::f`` -> ``f``."""
    return name.rsplit("::", 1)[-1]


def _is_cfg_test(ann: dict[str, object]) -> bool:
    """``#[cfg(test)]``, or ``test`` among the conditions of one ``all(...)``.

    The analyzer splits a condition at its commas, so ``all(test, unix)`` reads
    ``["all(test", "unix)"]``. ``any(test, ..)`` and ``not(test)`` also hold
    outside a test build and are not test-only; a nested group is not read.
    """
    args = ann.get("args")
    if ann.get("name") != "cfg" or not isinstance(args, list):
        return False
    text = ",".join(str(arg) for arg in args)
    inner = text[len("all("):-1] if text.startswith("all(") and text.endswith(")") else text
    return "test" in inner.split(",")


def rust_export_name(sym: Symbol) -> str | None:
    """The C symbol name a Rust function is exported under, or ``None``.

    ``None`` for a function without ``no_mangle`` / ``export_name`` (mangled)
    and for one under ``#[cfg(test)]``.
    """
    annotations = (sym.meta or {}).get("annotations") or []
    exported: str | None = None
    for ann in annotations:
        if not isinstance(ann, dict):
            continue  # pragma: no cover - defensive: the analyzer writes dicts
        if _is_cfg_test(ann):
            return None
        name = str(ann.get("name") or "")
        args = ann.get("args") or []
        kwargs = ann.get("kwargs") or {}
        match = _EXPORT_NAME.fullmatch(name.strip())
        if match:
            exported = match.group(1)
        elif name == "unsafe" and "export_name" in kwargs:
            exported = str(kwargs["export_name"])
        elif exported is None and (
            name == "no_mangle" or (name == "unsafe" and "no_mangle" in args)
        ):
            exported = _short_name(sym.name)
    return exported


def _libc_names() -> frozenset[str]:
    """C standard library / POSIX function names the shipped C I/O catalogue
    holds (its rows and its ``ambiguous_names``), community overlays left out.
    Read once per linker run."""
    from ..io_boundary import load_catalog

    catalog = load_catalog("c", include_defaults=False)
    return frozenset(p.name for p in catalog.primitives) | catalog.ambiguous_names


def _has_cfg(sym: Symbol) -> bool:
    return any(
        isinstance(ann, dict) and ann.get("name") == "cfg"
        for ann in (sym.meta or {}).get("annotations") or []
    )


def _rust_targets(exporters: list[Symbol]) -> tuple[list[Symbol], bool]:
    """The Rust functions a call to one exported name reaches, and whether they
    are cfg twins. ``([], False)`` when the name is ambiguous."""
    if len(exporters) == 1:
        return exporters, False
    if len({s.path for s in exporters}) == 1 and all(_has_cfg(s) for s in exporters):
        return sorted(exporters, key=lambda s: s.id), True
    return [], False


def _is_bare_call_stub(edge: Edge) -> bool:
    """An unresolved C/C++ ``calls`` stub naming a free function by bare name."""
    if edge.edge_type != "calls" or edge.is_resolved:
        return False
    if edge.src.split(":", 1)[0] not in _C_LANGUAGES:
        return False
    meta = edge.meta or {}
    return not (
        meta.get("qualifier")
        or meta.get("call_construct") == "method"
        or meta.get("receiver_type_hint")
        or meta.get("candidates")
    )


@dataclass
class RustCFfiLinkResult:
    """Result of C/C++ <-> Rust FFI linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def link_rust_c_ffi(symbols: list[Symbol], edges: list[Edge]) -> RustCFfiLinkResult:
    """Join C/C++ calls to exported Rust functions, and Rust calls through
    ``extern "C"`` declarations to C/C++ definitions with C linkage."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    exporters: dict[str, list[Symbol]] = {}
    c_defined: set[str] = set()
    c_linkage_defs: dict[str, list[Symbol]] = {}
    by_id: dict[str, Symbol] = {}
    wasm_files: set[str] = set()
    for sym in symbols:
        by_id[sym.id] = sym
        if sym.language == "rust":
            if any(
                isinstance(a, dict) and "wasm_bindgen" in str(a.get("name"))
                for a in (sym.meta or {}).get("annotations") or []
            ):
                wasm_files.add(sym.path)
            if sym.kind in _CALLABLE_KINDS and "ffi_import" not in (sym.meta or {}):
                export = rust_export_name(sym)
                if export:
                    exporters.setdefault(export, []).append(sym)
        elif sym.language in _C_LANGUAGES and sym.kind in _CALLABLE_KINDS:
            if "declaration" in sym.modifiers:
                continue
            c_defined.add(_short_name(sym.name))
            if sym.kind == "function" and (sym.meta or {}).get("c_linkage") is True:
                c_linkage_defs.setdefault(sym.name, []).append(sym)

    result_edges: list[Edge] = []
    libc = _libc_names()

    def _emit(stub: Edge, dst: Symbol, twins: bool) -> None:
        meta: dict[str, object] = {"bridge_kind": "ffi"}
        if twins:
            meta["disambiguation_fallback"] = True
        result_edges.append(Edge.create(
            src=stub.src,
            dst=dst.id,
            edge_type="calls",
            line=stub.line,
            confidence=_TWIN_CONFIDENCE if twins else _CONFIDENCE,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="rust_c_ffi_call",
            data_direction="src_to_dst",
            meta=meta,
            derived_from=[stub.src, dst.id, stub.id],
            resolved_by=resolved_by.KEY_MATCH,
        ))

    for edge in edges:
        if edge.edge_type != "calls":
            continue
        if _is_bare_call_stub(edge):
            ref = edge.dst_ref
            name = callee_name_of(
                edge.dst, meta=edge.meta,
                dst_ref_name=ref.name if ref is not None else None,
            )
        elif edge.is_resolved and edge.dst in by_id:
            target = by_id[edge.dst]
            if (
                target.language in _C_LANGUAGES
                and "declaration" in target.modifiers
                and edge.src.split(":", 1)[0] in _C_LANGUAGES
            ):
                name = target.name
            elif target.language == "rust" and edge.src.split(":", 1)[0] == "rust":
                _link_rust_import(
                    edge, target, wasm_files, exporters, c_linkage_defs, libc, _emit,
                )
                continue
            else:
                continue
        else:
            continue
        if not name or name in c_defined or name in libc:
            continue
        targets, twins = _rust_targets(exporters.get(name, []))
        for dst in targets:
            _emit(edge, dst, twins)

    run.duration_ms = int((time.time() - start_time) * 1000)
    return RustCFfiLinkResult(edges=result_edges, run=run)


def _link_rust_import(
    edge: Edge,
    decl: Symbol,
    wasm_files: set[str],
    exporters: dict[str, list[Symbol]],
    c_linkage_defs: dict[str, list[Symbol]],
    libc: frozenset[str],
    emit: _Emit,
) -> None:
    """A Rust call bound to an ``extern "C"`` declaration joins the one C/C++
    definition with C linkage of the name it links to."""
    binding = (decl.meta or {}).get("ffi_import")
    if not isinstance(binding, dict) or binding.get("abi") not in _C_ABIS:
        return
    if "js_namespace" in binding or "js_module" in binding or decl.path in wasm_files:
        return
    name = str(binding.get("foreign_name") or decl.name)
    defs = c_linkage_defs.get(name, [])
    if len(defs) != 1 or name in exporters or name in libc:
        return
    emit(edge, defs[0], False)


def _count_c_cpp_calls(ctx: LinkerContext) -> int:
    """Count C/C++ bare-name call stubs (candidates for a Rust export)."""
    return sum(1 for e in ctx.edges if _is_bare_call_stub(e))


def _count_rust_exports(ctx: LinkerContext) -> int:
    """Count Rust functions exported unmangled or declared in extern blocks."""
    return sum(
        1 for s in ctx.symbols
        if s.language == "rust"
        and ("ffi_import" in (s.meta or {}) or rust_export_name(s) is not None)
    )


RUST_C_FFI_REQUIREMENTS = [
    LinkerRequirement(
        name="c_cpp_bare_calls",
        description="C/C++ calls to free functions not defined in the repo",
        check=_count_c_cpp_calls,
        languages=("c", "cpp"),
    ),
    LinkerRequirement(
        name="rust_c_abi_functions",
        description="Rust #[no_mangle]/#[export_name] functions or extern \"C\" declarations",
        check=_count_rust_exports,
        languages=("rust",),
    ),
]


@register_linker(
    "rust-c-ffi-linker",
    priority=15,  # with the other C-ABI bridges (cgo 15), before protocol linkers
    description="C/C++ <-> Rust C-ABI bridge: calls to #[no_mangle]/#[export_name] "
                "functions and extern \"C\" declarations",
    requirements=RUST_C_FFI_REQUIREMENTS,
    activation=LinkerActivation(language_pairs=[("c", "rust"), ("cpp", "rust")]),
    # CNF: any-of C/C++ AND any-of the Rust producers.
    depends_on=[["c", "cpp"], producers_of("rust")],
)
def rust_c_ffi_linker(ctx: LinkerContext) -> LinkerResult:
    """Registry entry: wraps :func:`link_rust_c_ffi`."""
    result = link_rust_c_ffi(list(ctx.symbols), list(ctx.edges))
    return LinkerResult(symbols=[], edges=result.edges, run=result.run)
