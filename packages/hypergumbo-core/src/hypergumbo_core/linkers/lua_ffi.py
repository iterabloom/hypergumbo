# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: Lua FFI for connecting LuaJIT FFI calls to C function implementations.

This linker creates ``calls`` edges (tagged ``meta.bridge_kind="ffi"``) between
Lua code that uses LuaJIT's FFI interface and the C function implementations
those calls resolve to.

How It Works
------------
Source scanning of Lua files for two FFI call patterns:

1. **ffi.C.funcname()**: Direct calls to the default C namespace. The linker
   finds ``ffi.C.<name>(`` patterns and matches ``<name>`` against C function
   symbols. This covers the common case where ``ffi.cdef`` declares functions
   that are then called via ``ffi.C``.

2. **ffi.load("libname")**: Loads a shared library into a local variable
   (``local lib = ffi.load("mylib")``). The linker tracks the variable name
   and finds ``lib.<name>(`` calls, matching ``<name>`` against C symbols.

Targets are C or C++ ``function``/``method`` symbols (the linker activates
for both the lua/c and lua/cpp pairs). Call names starting with ``_`` are
skipped in both patterns.

Name collisions (INV-zuhub): when exactly one C/C++ symbol has the name,
the edge gets confidence 0.85. When several do, the lowest-id candidate is
chosen (no same-file preference, since caller and target are in different
languages), and the edge gets confidence 0.5 and
``meta.disambiguation_fallback=True``. This applies to both the source-scan
edges and the unresolved-edge edges described below.

After scanning, the linker also checks every existing edge of a LUA caller
whose destination is ``:unresolved`` (no edge-type filter is applied) and,
when the trailing name matches a C/C++ function symbol, emits a ``calls``
edge with ``evidence_type="luajit_ffi_lookup"`` (for cases where the Lua
analyzer produced an unresolved edge for an FFI call). Its target is a
symbol of the repository, so the edge is resolved, and it is marked
``resolved_by="name"``: the bind rests on the name alone. A call that
another language's analyzer left unresolved is not read (WI-patin, ADR-0064:
it used to be, and bound C, C++, Python and shell calls to a same-named C
function on a tree with no Lua at all). NOT DONE: the Lua call it does read
needs no ``ffi.cdef`` or ``ffi.load`` to be bound, and a name several
functions hold is still given to the lowest id.

Why This Design
---------------
- LuaJIT FFI uses string-based function names that only appear in ffi.cdef or
  ffi.C.name call sites, not in function signatures. Source scanning is needed.
- The ffi.cdef content is a C header string — we don't parse or detect it at
  all; ``ffi.C.<name>`` and ``lib.<name>`` calls are matched directly against
  C/C++ function symbols by name.
- Simple regex matching is sufficient: ``ffi.C.name(`` and ``var.name(`` are
  syntactically rigid patterns.
- Follows the source-scanning pattern established by pyffi and ruby_ffi linkers.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import resolved_by
from ..ir import AnalysisRun, Edge, PASS_VERSION, Symbol, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)
from ._text_filters import read_masked_source

PASS_ID = make_pass_id("lua-ffi-linker")

# ffi.C.funcname( — direct call to the default C namespace
_FFI_C_CALL_RE = re.compile(
    r'ffi\.C\.(\w+)\s*\(',
)

# local lib = ffi.load("libname") or lib = ffi.load('libname')
# Captures: group(1) = variable name, group(2) = library name
_FFI_LOAD_RE = re.compile(
    r'(?:local\s+)?(\w+)\s*=\s*ffi\.load\s*\(\s*["\'](\w+)["\']\s*\)',
)

# Template for attribute calls on a loaded library variable: var.funcname(
_LIB_CALL_RE_TEMPLATE = r'{var}\.(\w+)\s*\('


@dataclass
class LuaFFILinkResult:
    """Result of Lua FFI linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def _scan_lua_file_for_ffi_calls(
    file_path: Path,
) -> list[tuple[str, str, int]]:
    """Scan a Lua file for LuaJIT FFI calls.

    Returns a list of (func_name, evidence_type, line_number) tuples.
    evidence_type is 'luajit_ffi_c' or 'luajit_ffi_load'.
    """
    try:
        content = read_masked_source(file_path, encoding="utf-8", errors="replace")
    except (OSError, UnicodeDecodeError):  # pragma: no cover - defensive for I/O errors
        return []

    lines = content.splitlines()
    results: list[tuple[str, str, int]] = []

    # Track ffi.load variable names
    lib_vars: set[str] = set()

    for line_num, line in enumerate(lines, start=1):
        # Detect ffi.load("libname")
        load_match = _FFI_LOAD_RE.search(line)
        if load_match:
            var_name = load_match.group(1)
            lib_vars.add(var_name)

        # Detect ffi.C.funcname() calls
        for match in _FFI_C_CALL_RE.finditer(line):
            func_name = match.group(1)
            if func_name.startswith("_"):
                continue
            results.append((func_name, "luajit_ffi_c", line_num))

        # Detect lib.funcname() calls on loaded libraries
        for var_name in lib_vars:
            lib_re = re.compile(_LIB_CALL_RE_TEMPLATE.format(var=re.escape(var_name)))
            for match in lib_re.finditer(line):
                func_name = match.group(1)
                if func_name.startswith("_"):
                    continue
                results.append((func_name, "luajit_ffi_load", line_num))

    return results


def link_lua_ffi(
    repo_root: Path,
    lua_symbols: list[Symbol],
    c_symbols: list[Symbol],
    edges: list[Edge],
) -> LuaFFILinkResult:
    """Link Lua FFI calls to their C function implementations.

    Args:
        repo_root: Repository root path.
        lua_symbols: Lua symbols from the analyzer.
        c_symbols: C and C++ symbols from analyzers.
        edges: All existing edges (used for unresolved call matching).

    Returns:
        LuaFFILinkResult with ``calls`` edges (``meta.bridge_kind="ffi"``).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    seen_edges: set[tuple[str, str]] = set()  # (src_id, func_name) dedup

    # Build multi-value lookup for C/C++ functions by name. Multi-value
    # indexing surfaces cross-file short-name collisions so the FFI
    # resolver can downgrade ambiguous edges (INV-zuhub).
    c_lookup: dict[str, list[Symbol]] = {}
    for sym in c_symbols:
        if sym.kind in ("function", "method"):
            c_lookup.setdefault(sym.name, []).append(sym)

    def _resolve(name: str) -> tuple[Symbol, bool] | None:
        """Return ``(c_sym, is_fallback)`` for the C function ``name``,
        or ``None`` when no in-tree match exists. Picks
        deterministic-by-id when multiple candidates exist.
        """
        candidates = c_lookup.get(name)
        if not candidates:
            return None
        is_fallback = len(candidates) > 1
        c_sym = (
            candidates[0] if len(candidates) == 1
            else min(candidates, key=lambda s: s.id)
        )
        return (c_sym, is_fallback)

    # --- Phase 1: Scan Lua files for ffi.C / ffi.load calls ---
    # WI-lisan: every FFI-shaped call the scan finds, before resolution.
    found_ffi_calls: list[tuple[str, str, int]] = []

    lua_files: set[str] = set()
    for sym in lua_symbols:
        if sym.language == "lua":
            lua_files.add(sym.path)

    # Sorted: the order of the files is the order of the edges, which the
    # behavior map keeps; a set's order follows the per-process hash salt
    # (three seeds gave three edge orders, WI-supar).
    for lua_path_str in sorted(lua_files):
        lua_path = Path(lua_path_str)
        if not lua_path.is_absolute():
            lua_path = repo_root / lua_path

        if not lua_path.exists():
            continue

        ffi_calls = _scan_lua_file_for_ffi_calls(lua_path)
        found_ffi_calls.extend(ffi_calls)

        for func_name, evidence_type, line_num in ffi_calls:
            resolved = _resolve(func_name)
            if resolved is None:
                continue
            c_sym, is_fallback = resolved

            # Find the enclosing Lua symbol for this file
            src_sym = None
            for sym in lua_symbols:
                if sym.path == lua_path_str:
                    if src_sym is None:
                        src_sym = sym
                    elif sym.span and src_sym.span:
                        # Prefer the symbol that encloses this line
                        if (
                            sym.span.start_line <= line_num <= sym.span.end_line
                            and (
                                src_sym.span.start_line > line_num
                                or src_sym.span.end_line < line_num
                                or (sym.span.end_line - sym.span.start_line)
                                < (src_sym.span.end_line - src_sym.span.start_line)
                            )
                        ):
                            src_sym = sym

            if src_sym is None:  # pragma: no cover - defensive (path in set implies symbol exists)
                continue

            dedup_key: tuple[str, str] = (src_sym.id, func_name)
            if dedup_key in seen_edges:
                continue
            seen_edges.add(dedup_key)

            # Canonical 'calls' edge tagged meta['bridge_kind']='ffi'
            # (ADR-0023 §6). Downgraded when the FFI symbol name had
            # cross-file collisions (INV-zuhub).
            confidence = 0.5 if is_fallback else 0.85
            edge_meta: dict[str, object] = {"bridge_kind": "ffi"}
            if is_fallback:
                edge_meta["disambiguation_fallback"] = True
            result_edges.append(Edge.create(
                src=src_sym.id,
                dst=c_sym.id,
                edge_type="calls",
                line=line_num,
                confidence=confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=evidence_type,
                data_direction="src_to_dst",
                meta=edge_meta,
                # derived-from endpoints: the enclosing Lua symbol plus an FFI function-name match
                derived_from=[src_sym.id, c_sym.id],
                resolved_by=resolved_by.KEY_MATCH,
            ))

    # --- Phase 2: Match unresolved Lua call edges against C symbols ---
    for edge in edges:
        if not edge.dst.endswith(":unresolved"):
            continue
        # A Lua caller only: the language slot of the caller's id, which a
        # file-level call's anchor carries too. A call another language's
        # analyzer left unresolved is that language's to decide (WI-patin).
        if edge.src.split(":", 1)[0] != "lua":
            continue

        parts = edge.dst.split(":")
        if len(parts) < 5:
            continue
        call_name = parts[-2]  # second to last

        resolved = _resolve(call_name)
        if resolved is None:
            continue
        c_sym, is_fallback = resolved

        dedup_key = (edge.src, call_name)
        if dedup_key in seen_edges:
            continue
        seen_edges.add(dedup_key)

        # Canonical 'calls' edge tagged meta['bridge_kind']='ffi'
        # (ADR-0023 §6). Downgraded when the FFI symbol name had
        # cross-file collisions (INV-zuhub).
        confidence = 0.5 if is_fallback else 0.85
        edge_meta = {"bridge_kind": "ffi"}
        if is_fallback:
            edge_meta["disambiguation_fallback"] = True
        result_edges.append(Edge.create(
            src=edge.src,
            dst=c_sym.id,
            edge_type="calls",
            line=edge.line,
            confidence=confidence,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="luajit_ffi_lookup",
            data_direction="src_to_dst",
            meta=edge_meta,
            derived_from=[edge.src, c_sym.id, edge.id],
            # The unresolved edge's name slot, looked up among every C/C++
            # function of the repository: nothing scoped it. (No cdef or
            # load declares this name, unlike phase 1's key_match.)
            resolved_by=resolved_by.NAME,
        ))

    # Phase 2 emits whenever a name resolves, so a silent run is one whose
    # phase-1 FFI calls (if any) did not resolve.
    run.silence_reason = silence_reason_for_candidates(found_ffi_calls)
    run.duration_ms = int((time.time() - start_time) * 1000)

    return LuaFFILinkResult(edges=result_edges, run=run)


def _count_lua_files(ctx: LinkerContext) -> int:
    """Count Lua files that might use FFI."""
    count = 0
    seen_paths: set[str] = set()
    for sym in ctx.symbols:
        if sym.language == "lua":
            if sym.path not in seen_paths:
                seen_paths.add(sym.path)
                count += 1
    return count


def _count_c_functions(ctx: LinkerContext) -> int:
    """Count C/C++ function symbols available for FFI linking."""
    count = 0
    for sym in ctx.symbols:
        if sym.language in ("c", "cpp") and sym.kind in ("function", "method"):
            count += 1
    return count


LUA_FFI_REQUIREMENTS = [
    LinkerRequirement(
        name="lua_files",
        description="Lua files (potential LuaJIT FFI callers)",
        check=_count_lua_files,
        languages=("lua",),
    ),
    LinkerRequirement(
        name="c_functions",
        description="C/C++ function implementations (FFI targets)",
        check=_count_c_functions,
        languages=("c", "cpp"),
    ),
]


@register_linker(
    "lua-ffi-linker",
    priority=17,  # After pyffi (16), before protocol linkers
    description="Lua FFI bridge - links LuaJIT ffi.C/ffi.load calls to C function implementations",
    requirements=LUA_FFI_REQUIREMENTS,
    activation=LinkerActivation(
        language_pairs=[("lua", "c"), ("lua", "cpp")],
    ),
    # CNF: anchor (lua) AND any-of-impls (c/cpp).
    depends_on=[["lua"], ["c", "cpp"]],
)
def lua_ffi_linker(ctx: LinkerContext) -> LinkerResult:
    """Lua FFI linker for registry-based dispatch.

    Wraps link_lua_ffi() to use the LinkerContext/LinkerResult interface.
    """
    lua_symbols = [s for s in ctx.symbols if s.language == "lua"]
    c_symbols = [s for s in ctx.symbols if s.language in ("c", "cpp")]

    result = link_lua_ffi(ctx.repo_root, lua_symbols, c_symbols, ctx.edges)

    return LinkerResult(
        symbols=[],
        edges=result.edges,
        run=result.run,
    )
