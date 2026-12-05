# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: JNI for connecting Java native methods to C/C++/Rust implementations.

This linker creates ``calls`` edges (tagged ``meta.bridge_kind="native"``)
between Java native method declarations and their corresponding C/C++/Rust JNI
function implementations.

How It Works
------------
1. Find all Java method symbols marked as native (via the ``modifiers`` field,
   or the legacy ``meta.is_native`` flag)
2. Find all C/C++/Rust function symbols with JNI naming pattern (Java_Package_Class_Method)
3. Parse JNI function names to extract package, class, and method components
4. Match Java native methods to C/C++/Rust JNI functions by name: each JNI
   function is indexed under both ``Class.method`` and (when a package is
   present) ``pkg.Class.method``, so either Java-side form resolves
5. Create ``calls`` edges (``meta.bridge_kind="native"``) for matched pairs.
   A unique match gets confidence 0.95. When the Java method's name matches
   several JNI functions (for example, the short ``Class.method`` key shared
   by ``Java_pkg1_...`` and ``Java_pkg2_...``), the lowest-id candidate is
   chosen and the edge gets confidence 0.5 and
   ``meta.disambiguation_fallback=True`` (INV-zuhub)

JNI implementations can be written in C (.c), C++ (.cpp), or Rust (.rs) files.
Android NDK projects commonly use C++ for their JNI implementations. Rust
projects use #[no_mangle] extern "C" fn Java_* to implement the JNI ABI
(e.g., didkit exposes DIDKit functions to Java/Android via Rust JNI).

JNI Naming Convention
---------------------
Java class: com.example.MyClass
Java native method: processData
C/C++ function: Java_com_example_MyClass_processData

Special encodings in JNI names (per the JNI spec):
- Underscore (_) in Java names becomes _1 in C
- Semicolon (;) becomes _2
- Left bracket ([) becomes _3
- Unicode chars become _0xxxx

``parse_jni_function_name`` decodes only the ``_1`` escape; ``_2``, ``_3`` and
``_0xxxx`` are not decoded. A trailing ``__<sig>`` overload suffix is stripped
before splitting, so overloaded natives match on the un-suffixed name.

Why This Design
---------------
- Separate linker keeps language analyzers focused on their own language
- Two-phase approach (analyze, then link) allows for flexible composition
- Same pattern can be used for other cross-language bridges (e.g., Python C extensions)
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional

from .. import resolved_by
from ..ir import AnalysisRun, Edge, PASS_VERSION, Symbol, make_pass_id
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)

PASS_ID = make_pass_id("jni-linker")


# Requirement check functions for the linker contract
def _count_java_native_methods(ctx: LinkerContext) -> int:
    """Count Java methods with native modifier."""
    count = 0
    for sym in ctx.symbols:
        if sym.language != "java" or sym.kind != "method":
            continue
        is_native_via_modifiers = "native" in sym.modifiers
        is_native_via_meta = sym.meta.get("is_native", False) if sym.meta else False
        if is_native_via_modifiers or is_native_via_meta:
            count += 1
    return count


_JNI_IMPL_LANGUAGES = frozenset({"c", "cpp", "rust"})


def _count_c_cpp_jni_functions(ctx: LinkerContext) -> int:
    """Count C/C++/Rust functions with JNI naming convention (Java_...).

    JNI implementations can be written in C, C++, or Rust files. Android NDK
    projects commonly use C++; Rust projects use #[no_mangle] extern "C".
    """
    count = 0
    for sym in ctx.symbols:
        if sym.language in _JNI_IMPL_LANGUAGES and sym.kind == "function" and sym.name.startswith("Java_"):
            count += 1
    return count


# Define the linker requirements contract
JNI_REQUIREMENTS = [
    LinkerRequirement(
        name="java_native_methods",
        description="Java native method declarations",
        check=_count_java_native_methods,
        languages=("java",),
    ),
    LinkerRequirement(
        name="c_cpp_jni_functions",
        description="C/C++ JNI implementation functions (Java_*)",
        check=_count_c_cpp_jni_functions,
        languages=("c", "cpp", "rust"),
    ),
]


@dataclass
class JniLinkResult:
    """Result of JNI linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def parse_jni_function_name(name: str) -> Optional[dict[str, str]]:
    """Parse a JNI function name into package, class, and method components.

    Args:
        name: C function name, e.g., "Java_com_example_MyClass_processData"

    Returns:
        Dict with keys 'package', 'class', 'method', or None if not a JNI function.
    """
    if not name.startswith("Java_"):
        return None

    # Remove Java_ prefix
    rest = name[5:]  # "com_example_MyClass_processData"

    if not rest:
        return None

    # Handle overload suffix (e.g., __I for int parameter)
    # Overload suffixes start with __ followed by signature
    overload_match = re.search(r"__[A-Z\d_]+$", rest)
    if overload_match:
        rest = rest[:overload_match.start()]

    # Split by underscore
    parts = rest.split("_")

    if len(parts) < 2:
        return None

    # Handle _1 encoding (underscore in original Java name)
    # Reconstruct by joining _1 sequences
    decoded_parts: list[str] = []
    i = 0
    while i < len(parts):
        part = parts[i]
        # Check if next part is "1" (indicates underscore encoding)
        if i + 1 < len(parts) and parts[i + 1] == "1":
            # This is an encoded underscore
            decoded_parts.append(part + "_")
            i += 2
            # Continue accumulating if more _1 sequences
            while i < len(parts) and parts[i] == "1":
                decoded_parts[-1] += "_"
                i += 1
            if i < len(parts):
                decoded_parts[-1] += parts[i]
                i += 1
        else:
            decoded_parts.append(part)
            i += 1

    if len(decoded_parts) < 2:
        return None

    # Last part is the method name
    method = decoded_parts[-1]

    # Second to last is the class name
    class_name = decoded_parts[-2]

    # Everything before that is the package
    package_parts = decoded_parts[:-2]
    package = ".".join(package_parts)

    return {
        "package": package,
        "class": class_name,
        "method": method,
    }


def _build_jni_lookup(native_symbols: list[Symbol]) -> dict[str, list[Symbol]]:
    """Build a multi-value lookup table from JNI-style names to C/C++ symbols.

    Maps Java method names to all matching C/C++/Rust implementations. Each
    native symbol is indexed under both the short form (``MyClass.method``)
    and the fully-qualified form (``com.example.MyClass.method``) when the
    package is present, so a Java-side lookup that emits either form can
    resolve.

    Multi-value indexing surfaces cross-package short-name collisions
    (e.g. ``Java_pkg1_MyClass_method`` and ``Java_pkg2_MyClass_method``
    both share the short key ``MyClass.method``) so INV-zuhub fallback
    annotation can downgrade the resulting ``calls`` edges.

    JNI implementations can be in .c, .cpp, or .rs files.
    """
    lookup: dict[str, list[Symbol]] = {}

    for sym in native_symbols:
        if sym.language not in _JNI_IMPL_LANGUAGES or sym.kind != "function":
            continue

        parsed = parse_jni_function_name(sym.name)
        if parsed is None:
            continue

        # Build the short name (ClassName.method)
        short_name = f"{parsed['class']}.{parsed['method']}"
        lookup.setdefault(short_name, []).append(sym)

        # Also add fully qualified name if package is present
        if parsed["package"]:
            fq_name = f"{parsed['package']}.{parsed['class']}.{parsed['method']}"
            lookup.setdefault(fq_name, []).append(sym)

    return lookup


def link_jni(java_symbols: list[Symbol], native_symbols: list[Symbol]) -> JniLinkResult:
    """Link Java native methods to their C/C++/Rust JNI implementations.

    Args:
        java_symbols: Symbols from Java analyzer
        native_symbols: Symbols from C, C++, and Rust analyzers

    Returns:
        JniLinkResult with ``calls`` edges (``meta.bridge_kind="native"``).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    edges: list[Edge] = []

    # Build lookup table for C/C++ JNI functions
    jni_lookup = _build_jni_lookup(native_symbols)

    # Find Java native methods and link to C/C++ implementations
    for sym in java_symbols:
        if sym.language != "java":
            continue

        if sym.kind != "method":
            continue

        # Check if this is a native method (via modifiers field or legacy meta.is_native)
        is_native_via_modifiers = "native" in sym.modifiers
        is_native_via_meta = sym.meta.get("is_native", False) if sym.meta else False
        if not (is_native_via_modifiers or is_native_via_meta):
            continue

        # Look up the corresponding C/C++/Rust function.
        # sym.name is like "MyClass.processData" or "com.example.MyClass.processData".
        # When the Java side emits the short form and multiple native files
        # define matching JNI functions across packages, pick the
        # deterministic-by-id candidate and downgrade the edge to
        # ``confidence <= 0.5`` with the disambiguation_fallback flag.
        candidates = jni_lookup.get(sym.name)
        if not candidates:
            continue
        is_fallback = len(candidates) > 1
        native_sym = (
            candidates[0] if len(candidates) == 1
            else min(candidates, key=lambda s: s.id)
        )
        confidence = 0.5 if is_fallback else 0.95
        edge_meta: dict[str, object] = {
            "bridge_kind": "native",
            "detection_pattern": "jni_naming_convention",
        }
        if is_fallback:
            edge_meta["disambiguation_fallback"] = True
        # ADR-0023 §6 Phase 3 (WI-mifor-vabul): canonical 'calls'
        # + meta['bridge_kind']='native'.
        edge = Edge.create(
            src=sym.id,
            dst=native_sym.id,
            edge_type="calls",
            line=sym.span.start_line if sym.span else 0,
            confidence=confidence,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="naming_convention",
            data_direction="src_to_dst",
            meta=edge_meta,
            # derived-from endpoints: the two are joined by the JNI mangled-name convention alone
            derived_from=[sym.id, native_sym.id],
            resolved_by=resolved_by.KEY_MATCH,
        )
        edges.append(edge)

    run.duration_ms = int((time.time() - start_time) * 1000)

    return JniLinkResult(edges=edges, run=run)


# Register the linker with the registry for unified dispatch
@register_linker(
    "jni-linker",
    priority=10,  # Early priority - JNI linking should happen before other linkers
    description="Java/C/C++/Rust JNI bridge - links native method declarations to C/C++/Rust implementations",
    requirements=JNI_REQUIREMENTS,
    activation=LinkerActivation(language_pairs=[("java", "c"), ("java", "cpp"), ("java", "rust")]),
    # CNF: anchor (java) AND any-of-impls (c/cpp/rust).
    # WI-juzig: rust has two producers (tree-sitter ``rust``, SCIP ``rust_analyzer``);
    # either satisfies the impl-side clause. Java has two as well (tree-sitter
    # ``java``, SCIP ``scip_java``); either satisfies the anchor clause.
    depends_on=[["java", "scip_java"], ["c", "cpp", "rust", "rust_analyzer"]],
)
def jni_linker(ctx: LinkerContext) -> LinkerResult:
    """JNI linker for registry-based dispatch.

    This wraps link_jni() to use the LinkerContext/LinkerResult interface.
    JNI implementations can be in C (.c), C++ (.cpp), or Rust (.rs) files.
    """
    # Separate Java and C/C++/Rust symbols
    java_symbols = [s for s in ctx.symbols if s.language == "java"]
    native_symbols = [s for s in ctx.symbols if s.language in _JNI_IMPL_LANGUAGES]

    result = link_jni(java_symbols, native_symbols)

    return LinkerResult(
        symbols=[],
        edges=result.edges,
        run=result.run,
    )
