# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: Node.js N-API for connecting JavaScript/TypeScript calls to C/C++ addon functions.

This linker creates ``calls`` edges (tagged ``meta.bridge_kind="napi"``)
between JavaScript/TypeScript code that calls into native addons and the C/C++
functions that register those exports via the N-API or node-addon-api
interfaces.

How It Works
------------
Two-phase source scanning of C/C++ files:

1. **N-API (C)**: Scans for ``napi_create_function(env, "funcName", ...)``
   which registers a C function under a string name. The linker uses that
   string literal as the JS-visible name and maps it to the C callback
   function. ``napi_set_named_property`` is NOT consulted: the
   ``_NAPI_SET_NAMED_PROPERTY_RE`` pattern is defined but unused, so an export
   published under a different property name is not matched.

2. **node-addon-api (C++)**: Scans for these registrations of C++ functions
   under JS-visible names:

   - ``exports.Set("name", ...)`` or ``target.Set("name", ...)`` wrapping
     ``Napi::Function::New(env, FuncRef)`` or the template form
     ``Napi::Function::New<FuncRef>(env)``
   - ``InstanceMethod("name", &Class::Method)`` and the template form
     ``InstanceMethod<&Class::Method>("name")``
   - ``StaticMethod("name", &Class::Method)`` and the template form
     ``StaticMethod<&Class::Method>("name")``
   - ``InstanceAccessor("name", &Class::Getter, &Class::Setter)``, which binds
     only the getter; the setter is not linked

After building a map of {js_export_name -> C/C++ symbol}, the linker iterates
every existing edge whose destination is ``:unresolved`` (no language filter is
applied) and resolves it against the export map by its trailing name.

The export map is keyed by JS name and keeps EVERY C/C++ function the name is
registered to, in scan order (C/C++ files sorted by path, then registration
order within a file). A JS call to a name registered to one function gets one
edge; a name registered to several functions (two addons each exporting
``hello``) gets an edge to each, every one downgraded as below, because which
addon the JS side loaded is not known from the call. It used to keep the last
registration scanned, over files taken from a ``set``, so the function the
call reached followed the per-process hash salt (WI-rumuv).

Name collisions (INV-zuhub): when the registered C/C++ name matches exactly
one ``function``/``method`` symbol, the edge gets confidence 0.85. When it
matches several, the one the registering file defines is the target, at
0.85 (``_registration_sites.registered_function``: the name resolves inside
its own translation unit); only when several other files define it is the
lowest-id candidate chosen, with confidence 0.5 and
``meta.disambiguation_fallback=True``. An edge to one of several functions a
JS name is registered to gets the same 0.5 and flag.

Why This Design
---------------
- N-API addons expose C/C++ functions under string names chosen at registration
  time, not at the function definition. Source scanning is required because the
  string names appear only in the init function, not in the function signatures.
- Simple regex matching is sufficient: the patterns are syntactically rigid
  (N-API macros, node-addon-api template calls).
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
from ..same_site import before_the_verdict
from ..type_backends import producers_of
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)
from ._registration_sites import registered_function
from ._text_filters import read_masked_source

PASS_ID = make_pass_id("napi-linker")

# --- N-API C patterns ---
# napi_create_function(env, "funcName", NAPI_AUTO_LENGTH, CCallback, NULL, &result)
# Captures: group(1) = JS export name, group(2) = C callback function name
_NAPI_CREATE_FUNCTION_RE = re.compile(
    r'napi_create_function\s*\(\s*\w+\s*,\s*"(\w+)"\s*,'
    r'\s*\w+\s*,\s*(\w+)',
)

# napi_set_named_property(env, exports, "name", value)
# Captures: group(1) = export name
_NAPI_SET_NAMED_PROPERTY_RE = re.compile(
    r'napi_set_named_property\s*\(\s*\w+\s*,\s*\w+\s*,\s*"(\w+)"',
)

# --- node-addon-api C++ patterns ---
# exports.Set("name", Napi::Function::New(env, CppFunc))
# Captures: group(1) = JS export name, group(2) = C++ function reference
_NAPI_EXPORTS_SET_RE = re.compile(
    r'(?:exports|target)\s*\.\s*Set\s*\(\s*"(\w+)"\s*,\s*'
    r'Napi::Function::New\s*\(\s*\w+\s*,\s*(\w+)',
)

# WI-vozad: template form, Napi::Function::New<MyFunc>(env)
# Common idiomatic shape — the callback is a template argument rather than
# a function-call argument. Captures: group(1)=JS name, group(2)=callback.
_NAPI_EXPORTS_SET_TEMPLATE_RE = re.compile(
    r'(?:exports|target)\s*\.\s*Set\s*\(\s*"(\w+)"\s*,\s*'
    r'Napi::Function::New\s*<\s*&?\s*([\w:]+)\s*>\s*\(',
)

# InstanceMethod("jsName", &ClassName::MethodName)
# Captures: group(1) = JS method name, group(2) = C++ class::method
_INSTANCE_METHOD_RE = re.compile(
    r'InstanceMethod\s*\(\s*"(\w+)"\s*,\s*&(\w+::\w+)',
)

# WI-vozad: InstanceMethod<&ClassName::MethodName>("jsName")
# Template-argument form, common in modern node-addon-api projects.
# Captures: group(1) = C++ class::method, group(2) = JS method name.
_INSTANCE_METHOD_TEMPLATE_RE = re.compile(
    r'InstanceMethod\s*<\s*&\s*(\w+::\w+)\s*>\s*\(\s*"(\w+)"',
)

# StaticMethod("jsName", &ClassName::MethodName) — same pattern
_STATIC_METHOD_RE = re.compile(
    r'StaticMethod\s*\(\s*"(\w+)"\s*,\s*&(\w+::\w+)',
)

# WI-vozad: StaticMethod<&ClassName::MethodName>("jsName") template form.
_STATIC_METHOD_TEMPLATE_RE = re.compile(
    r'StaticMethod\s*<\s*&\s*(\w+::\w+)\s*>\s*\(\s*"(\w+)"',
)

# WI-vozad: InstanceAccessor("jsName", &ClassName::Getter, &ClassName::Setter)
# Property accessors exposed to JS. Captures: group(1)=JS name, group(2)=getter.
# Setter is the third arg but we point the bridge at the getter; both share
# the same JS attribute name from the consumer's perspective.
_INSTANCE_ACCESSOR_RE = re.compile(
    r'InstanceAccessor\s*\(\s*"(\w+)"\s*,\s*&(\w+::\w+)',
)


# A literal every scan pattern below contains: a file with none of them is not
# parsed for masking (``read_masked_source``'s ``needles``). Keep in step with
# the patterns; ``tests/test_napi_linker.py`` checks every pattern against it.
_SCAN_NEEDLES = (
    "napi_create_function",
    "Napi::Function::New",
    "InstanceMethod",
    "StaticMethod",
    "InstanceAccessor",
)


@dataclass
class NAPILinkResult:
    """Result of N-API linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def _scan_c_cpp_file_for_napi_exports(
    file_path: Path,
) -> list[tuple[str, str, str]]:
    """Scan a C/C++ file for N-API export registrations.

    Returns a list of (js_name, c_cpp_name, evidence_type) tuples where:
    - js_name: The name exported to JavaScript
    - c_cpp_name: The C/C++ function/method name implementing it
    - evidence_type: 'napi_create_function' or 'napi_addon_api'
    """
    try:
        content = read_masked_source(
            file_path, encoding="utf-8", errors="replace", needles=_SCAN_NEEDLES,
        )
    except (OSError, UnicodeDecodeError):  # pragma: no cover - defensive for I/O errors
        return []

    results: list[tuple[str, str, str]] = []

    # Phase 1: N-API C patterns
    for match in _NAPI_CREATE_FUNCTION_RE.finditer(content):
        js_name = match.group(1)
        c_callback = match.group(2)
        results.append((js_name, c_callback, "napi_create_function"))

    # Phase 2: node-addon-api C++ patterns
    for match in _NAPI_EXPORTS_SET_RE.finditer(content):
        js_name = match.group(1)
        cpp_func = match.group(2)
        results.append((js_name, cpp_func, "napi_addon_api"))

    # WI-vozad: template-form Napi::Function::New<F>(env)
    for match in _NAPI_EXPORTS_SET_TEMPLATE_RE.finditer(content):
        js_name = match.group(1)
        cpp_func = match.group(2)
        results.append((js_name, cpp_func, "napi_addon_api"))

    for match in _INSTANCE_METHOD_RE.finditer(content):
        js_name = match.group(1)
        cpp_method = match.group(2)
        results.append((js_name, cpp_method, "napi_addon_api"))

    # WI-vozad: template-form InstanceMethod<&C::m>("name") — args swapped.
    for match in _INSTANCE_METHOD_TEMPLATE_RE.finditer(content):
        cpp_method = match.group(1)
        js_name = match.group(2)
        results.append((js_name, cpp_method, "napi_addon_api"))

    for match in _STATIC_METHOD_RE.finditer(content):
        js_name = match.group(1)
        cpp_method = match.group(2)
        results.append((js_name, cpp_method, "napi_addon_api"))

    # WI-vozad: template-form StaticMethod<&C::m>("name").
    for match in _STATIC_METHOD_TEMPLATE_RE.finditer(content):
        cpp_method = match.group(1)
        js_name = match.group(2)
        results.append((js_name, cpp_method, "napi_addon_api"))

    # WI-vozad: InstanceAccessor("name", &C::Getter, &C::Setter) — point
    # the bridge edge at the getter; that's the read path. The setter
    # binding still happens but is rarely the documented JS API surface.
    for match in _INSTANCE_ACCESSOR_RE.finditer(content):
        js_name = match.group(1)
        cpp_method = match.group(2)
        results.append((js_name, cpp_method, "napi_addon_api"))

    return results


def link_napi(
    repo_root: Path,
    js_symbols: list[Symbol],
    c_cpp_symbols: list[Symbol],
    edges: list[Edge],
) -> NAPILinkResult:
    """Link N-API exports to their JavaScript/TypeScript callers.

    Args:
        repo_root: Repository root path.
        js_symbols: JavaScript/TypeScript symbols from analyzers.
        c_cpp_symbols: C and C++ symbols from analyzers.
        edges: All existing edges (used for unresolved call matching).

    Returns:
        NAPILinkResult with ``calls`` edges (``meta.bridge_kind="napi"``).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    seen_edges: set[tuple[str, str]] = set()  # (src_id, js_name) dedup

    # Build multi-value lookup for C/C++ functions by name. INV-zuhub:
    # multi-value indexing surfaces cross-file short-name collisions so
    # the napi resolver can downgrade ambiguous edges.
    c_cpp_lookup: dict[str, list[Symbol]] = {}
    for sym in c_cpp_symbols:
        if sym.kind in ("function", "method"):
            c_cpp_lookup.setdefault(sym.name, []).append(sym)

    # Scan C/C++ files for N-API export registrations. Map: js_export_name ->
    # {target id: (c_cpp_symbol, evidence_type, is_fallback)}, every distinct
    # function the name is registered to, first registration of each kept.
    export_map: dict[str, dict[str, tuple[Symbol, str, bool]]] = {}

    c_cpp_files: set[str] = set()
    for sym in c_cpp_symbols:
        if sym.language in ("c", "cpp") and sym.kind in ("function", "method"):
            c_cpp_files.add(sym.path)
    # WI-lisan: every N-API export the scan finds, before resolution.
    found_exports: list[tuple[str, str, str]] = []

    # Sorted: the scan order is the order of a JS name's targets and edges, and
    # a set's order follows the per-process hash salt (WI-rumuv).
    for c_path_str in sorted(c_cpp_files):
        c_path = Path(c_path_str)
        if not c_path.is_absolute():
            c_path = repo_root / c_path

        if not c_path.exists():
            continue

        napi_exports = _scan_c_cpp_file_for_napi_exports(c_path)
        found_exports.extend(napi_exports)

        for js_name, c_cpp_name, evidence_type in napi_exports:
            # Look up the C/C++ symbol by function name: the registering
            # file's own function of that name, else (several other files
            # define it) the lowest id, flagged as a fallback.
            candidates = c_cpp_lookup.get(c_cpp_name)
            if not candidates:
                continue
            target_sym, is_fallback = registered_function(candidates, c_path_str)
            export_map.setdefault(js_name, {}).setdefault(
                target_sym.id, (target_sym, evidence_type, is_fallback),
            )

    # Match unresolved JS/TS edges against the export map. A call a type
    # backend already answered, at every line the stub stands for, is not
    # open: an addon's export of the same name is no second answer to
    # ``box.send()`` on the repository's own ``Outbox``.
    answers = before_the_verdict(js_symbols, edges)
    for edge in edges:
        if not edge.dst.endswith(":unresolved"):
            continue
        if answers.wholly(edge):
            continue

        # Extract the function name from the unresolved dst
        # Format: "javascript:path:0-0:name:unresolved"
        parts = edge.dst.split(":")
        if len(parts) < 5:
            continue
        call_name = parts[-2]  # second to last

        if call_name not in export_map:
            continue

        dedup_key = (edge.src, call_name)
        if dedup_key in seen_edges:
            continue
        seen_edges.add(dedup_key)

        targets = export_map[call_name]
        # A name registered to several functions: the JS call reaches one of
        # them, and which is not known here, so each gets an edge, downgraded.
        name_is_ambiguous = len(targets) > 1
        for target_sym, evidence_type, is_fallback in targets.values():
            # ADR-0023 §6 Phase 3 (WI-mifor-vabul): canonical 'calls'
            # + meta['bridge_kind']='napi'. INV-zuhub: downgrade when the
            # C/C++ function name had cross-file collisions in the in-tree
            # symbol table, or the JS name is registered to several functions.
            downgraded = is_fallback or name_is_ambiguous
            confidence = 0.5 if downgraded else 0.85
            edge_meta: dict[str, object] = {"bridge_kind": "napi"}
            if downgraded:
                edge_meta["disambiguation_fallback"] = True
            result_edges.append(Edge.create(
                src=edge.src,
                dst=target_sym.id,
                edge_type="calls",
                line=edge.line,
                confidence=confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=evidence_type,
                data_direction="src_to_dst",
                meta=edge_meta,
                derived_from=[edge.src, target_sym.id, edge.id],
                resolved_by=resolved_by.KEY_MATCH,
            ))

    run.silence_reason = silence_reason_for_candidates(found_exports)
    run.duration_ms = int((time.time() - start_time) * 1000)

    return NAPILinkResult(edges=result_edges, run=run)


def _count_js_ts_files(ctx: LinkerContext) -> int:
    """Count JavaScript/TypeScript files that might import native addons."""
    count = 0
    seen_paths: set[str] = set()
    for sym in ctx.symbols:
        if sym.language in ("javascript", "typescript"):
            if sym.path not in seen_paths:
                seen_paths.add(sym.path)
                count += 1
    return count


def _count_c_cpp_functions(ctx: LinkerContext) -> int:
    """Count C/C++ function symbols available for N-API linking."""
    count = 0
    for sym in ctx.symbols:
        if sym.language in ("c", "cpp") and sym.kind in ("function", "method"):
            count += 1
    return count


NAPI_REQUIREMENTS = [
    LinkerRequirement(
        name="js_ts_files",
        description="JavaScript/TypeScript files (potential native addon callers)",
        check=_count_js_ts_files,
        languages=("javascript", "typescript"),
    ),
    LinkerRequirement(
        name="c_cpp_functions",
        description="C/C++ function implementations (potential N-API addon sources)",
        check=_count_c_cpp_functions,
        languages=("c", "cpp"),
    ),
]


@register_linker(
    "napi-linker",
    priority=13,  # After JNI (10), before cgo (15)
    description="Node.js N-API bridge - links JavaScript/TypeScript calls to C/C++ native addon functions",
    requirements=NAPI_REQUIREMENTS,
    activation=LinkerActivation(
        language_pairs=[
            ("javascript", "c"),
            ("javascript", "cpp"),
            ("typescript", "c"),
            ("typescript", "cpp"),
        ],
    ),
    # CNF: anchor (javascript — JS/TS share the analyzer pass id) AND
    # any-of-impls (c/cpp).
    depends_on=[producers_of("javascript"), ["c", "cpp"]],
)
def napi_linker(ctx: LinkerContext) -> LinkerResult:
    """N-API linker for registry-based dispatch.

    Wraps link_napi() to use the LinkerContext/LinkerResult interface.
    """
    js_symbols = [
        s for s in ctx.symbols if s.language in ("javascript", "typescript")
    ]
    c_cpp_symbols = [s for s in ctx.symbols if s.language in ("c", "cpp")]

    result = link_napi(ctx.repo_root, js_symbols, c_cpp_symbols, ctx.edges)

    return LinkerResult(
        symbols=[],
        edges=result.edges,
        run=result.run,
    )
