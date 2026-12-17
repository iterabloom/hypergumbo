# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: inheritance for creating extends/implements/includes edges.

This linker creates graph edges from base_classes metadata (extends/implements)
and from included_modules metadata (includes), providing a single implementation
that works across ALL languages instead of duplicating edge creation logic in
each analyzer.

How It Works
------------
1. Finds type-like symbols (``type_like_kind_names()``: class, interface,
   struct, trait, protocol, enum, record, ...) with base_classes metadata (for
   extends/implements) and class/module symbols with included_modules metadata
   (for includes)
2. For each base class name, looks up the target symbol
3. Creates extends (for classes) or implements (for interfaces) edges. The
   edge type follows the SOURCE as well as the target: an inherently-abstract
   source (interface / trait / protocol) only ever *extends* its bases —
   Java/TS/PHP ``interface A extends B``, Scala ``trait A extends B``, Swift
   ``protocol A: B`` — so its edges are ``extends`` even to an interface
   target (WI-kalug). Only a concrete type *implements* an interface.
4. When a base resolves to no in-tree symbol (an external/stdlib base), mints an
   unresolved-external ``extends`` edge instead of dropping the relationship.
   This is the framework-agnostic chokepoint form of the per-analyzer
   external-base fallbacks (py.py / js_ts), covering EVERY OO language
   (Kotlin, Ruby, Java, ...) and the Python dotted bases the analyzer defers
   (history: WI-jubag Approach C). A BARE external base targets the
   ``external`` sentinel module (``{lang}:external:0-0:{name}:unresolved``),
   which is INV-nuzas-safe by construction. A QUALIFIED one keeps the
   qualifier it was written with as its module (Ruby ``ActiveRecord::Base``
   -> ``ruby:ActiveRecord:0-0:Base:unresolved``, with an ``ExternalRef``),
   the same target ``_qualified_external_edge`` gives it when an in-tree
   namesake fails to fit, so the target never depends on whether the tree
   holds an unrelated class of that last name, and ``ActiveRecord::Base`` and
   ``ActiveJob::Base`` are two nodes, not one ``Base`` (WI-fivor). A
   name-based dedup lets this coexist with the per-analyzer fallbacks
   without double-emitting. See ``_external_base_edge``.
   A base an analyzer already classified as external THROUGH THE FILE'S
   IMPORTS (an unresolved edge with an ``ExternalRef``) is not looked up in
   the tree at all: this linker has no import context, and retrying such a
   base's last segment would bind Python's ``unittest.TestCase`` to Django's
   own ``TestCase`` (history: WI-ratid).
   A QUALIFIED base (``System.Exception``, ``std::exception``, ``io.Writer``,
   ``java.util.ArrayList<T>``) binds its last segment only to an in-tree
   candidate whose ``qualified_name`` equals the written base or either ends
   with the other on a segment boundary (``_qualifier_fit``, WI-pivap); of
   several that fit, those sharing the most trailing segments with the written
   base win within a language (``_closest_fits``: Scala ``Outer.Inner`` binds a
   nested ``Outer.Inner``, not a package-less top-level ``Inner``); when
   none fits, candidates with no qualified name keep the name binding. When
   every candidate records one and none fits, the base is
   external, with the written qualifier as its module
   (``_qualified_external_edge``). A BARE base gets the same check when its
   analyzer recorded the import it came through (``meta["base_class_imports"]``:
   PHP ``use``, Groovy / Scala imports, C# ``using`` aliases), and a C# bare
   base is checked against ``meta["visible_namespaces"]`` (its namespace chain
   and ``using`` namespaces; ``_namespace_fit``). PHP ``\\Foo\\Bar`` bases
   are split on ``\\``.
   A class an interface definition generates (``meta["generated_from"]``:
   ``PCacheParent`` from ``PCache.ipdl``) stands for the forward declaration
   of the same qualified name (``_generated_base_first``).
5. Also emits ``includes`` edges (evidence_type=ast_includes) from
   ``included_modules`` metadata for Ruby mixins (WI-hatip), resolving module
   names via a dedicated module-name map
6. Runs BEFORE type_hierarchy linker (which needs these edges)

Why a Linker Instead of Per-Analyzer Logic
------------------------------------------
- Analyzers only need to extract base_classes metadata (language-specific)
- Edge creation is identical across languages (language-agnostic)
- Single point of logic for META-001 compliance
- New language support only requires metadata extraction, not edge creation
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from ..type_visibility import dotted as _dotted
from ..ir import PASS_VERSION, AnalysisRun, Edge, ExternalRef, Symbol, make_pass_id
from ..symbol_kinds import abstract_type_kind_names, type_like_kind_names
from ._cpp_classes import INTERFACE_DEFINITION_LANGUAGES, path_affinity
from .registry import LinkerContext, LinkerResult, register_linker, always_on_unreviewed

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("inheritance-linker")

# WI-jubag Approach C: a base name is only externalized when its canonical
# (last) segment is a syntactically valid identifier. This rejects the raw
# expression text a dynamic superclass leaves in ``base_classes`` — e.g. Ruby
# ``class Foo < Struct.new(:a)`` records ``"Struct.new(:a)"`` — so the
# chokepoint never mints a garbage external target.
_CLEAN_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: How a written base is rooted at the global namespace: C# ``global::``,
#: Ruby / C++ ``::``, PHP ``\\``. Read by ``_qualified_external_edge``.
_GLOBAL_ROOTS = ("global::", "::", "\\")


def _build_symbol_maps(
    symbols: list[Symbol],
) -> tuple[
    dict[str, list[Symbol]],
    dict[str, list[Symbol]],
    dict[str, list[Symbol]],
]:
    """Build multi-value lookup maps for classes, interfaces, and modules.

    Uses list values to handle name collisions (e.g., multiple classes named
    'Model' across different files). Resolution is done by
    ``resolve_target_symbol`` using same-file preference and deterministic
    fallback.

    Returns:
        Tuple of (class_by_name, interface_by_name, module_by_name) dicts
        mapping name to list of Symbol candidates. The module map is used
        by WI-hatip's `includes`-edge emission to resolve Ruby
        ``include``/``extend`` mixin targets; modules and classes are
        independent symbol kinds so a name collision between them
        shouldn't shadow either.
    """
    class_by_name: dict[str, list[Symbol]] = {}
    interface_by_name: dict[str, list[Symbol]] = {}
    module_by_name: dict[str, list[Symbol]] = {}

    for sym in symbols:
        if sym.kind in ("class", "struct"):
            if sym.name not in class_by_name:
                class_by_name[sym.name] = []
            class_by_name[sym.name].append(sym)
        elif sym.kind in ("interface", "trait", "protocol"):
            # Traits (Scala, Groovy, Rust) and protocols (Objective-C) are
            # semantically like interfaces — index alongside interfaces so
            # the linker produces `implements` edges for conformance.
            if sym.name not in interface_by_name:
                interface_by_name[sym.name] = []
            interface_by_name[sym.name].append(sym)
        elif sym.kind == "module":
            if sym.name not in module_by_name:
                module_by_name[sym.name] = []
            module_by_name[sym.name].append(sym)

    return class_by_name, interface_by_name, module_by_name


def resolve_target_symbol(
    name: str,
    child_sym: Symbol,
    candidates_by_name: dict[str, list[Symbol]],
) -> tuple[Symbol, bool] | None:
    """Resolve a base class/interface name to a specific Symbol.

    When multiple symbols share the same name (e.g., test stubs named 'Model'),
    uses a priority cascade:

    1. Cross-language gating (WI-zozuz): drop candidates whose language differs
       from the child's. Inheritance is structurally a same-language relation;
       FFI conformance is the territory of dedicated bridge linkers (PyO3,
       cffi, wasm_bindgen, jni). Without this filter, a Python
       ``class FooModule(nn.Module)`` collapses to ``base_classes=["Module"]``
       and would produce an ``implements`` edge to a Rust ``Module`` trait.
    2. Same-file match: prefer the candidate defined in the same file as the child
    3. Deterministic fallback: first by sorted symbol ID

    The centralized linker does not have per-file import context (unlike
    per-analyzer resolvers), so import-based disambiguation is not available.

    Args:
        name: The base class/interface name to resolve
        child_sym: The child symbol (for file context)
        candidates_by_name: Multi-value lookup: name -> list of candidates

    Returns:
        ``(symbol, is_fallback)`` tuple where ``is_fallback`` is True iff the
        match was made by simple-name short-form without import-context
        disambiguation (the deterministic-by-sorted-ID branch). Per INV-zuhub,
        edges built from a fallback match must carry ``confidence <= 0.5`` and
        ``meta["disambiguation_fallback"] = True``. Returns None if no match.
    """
    candidates = candidates_by_name.get(name)
    if not candidates:
        return None

    # Cross-language gating: only consider same-language candidates.
    candidates = [c for c in candidates if c.language == child_sym.language]
    if not candidates:
        return None

    if len(candidates) == 1:
        return candidates[0], False

    child_path = child_sym.path or ""

    # 1. Same-file match: prefer candidate in the same file (precision)
    same_file = [c for c in candidates if c.path == child_path]
    if len(same_file) == 1:
        return same_file[0], False

    # 2. Deterministic fallback: first by symbol ID (sorted for stability).
    #    INV-zuhub flags this branch so the caller can downgrade the edge.
    candidates_sorted = sorted(candidates, key=lambda c: c.id)
    return candidates_sorted[0], True


def _generated_base_first(candidates: list[Symbol], child: Symbol) -> list[Symbol]:
    """``candidates`` with each class an interface definition generates standing
    for its C++ forward declaration.

    ``class PCacheParent;`` in a header and the class the build writes from
    ``PCache.ipdl`` (``meta["generated_from"]``) are one class, and the ``.ipdl``
    says what it is. A class the tree DEFINES under that qualified name (a
    checked-in generated header: a body over several lines) wins over both. A
    definition kept once per platform (``widget/cocoa/PCompositorWidget.ipdl``,
    ``widget/gtk/...``) generates several classes of one name: the one nearest
    the child's file.
    """
    generated = [c for c in candidates if "generated_from" in (c.meta or {})]
    if not generated:
        return candidates
    written = [c for c in candidates if "generated_from" not in (c.meta or {})]
    defined = {
        c.qualified_name for c in written
        if c.span is not None and c.span.end_line > c.span.start_line
    }
    kept = [
        nearest
        for name in dict.fromkeys(g.qualified_name for g in generated)
        if name not in defined
        for nearest in path_affinity(
            [g for g in generated if g.qualified_name == name], child.path,
        )
    ]
    names = {g.qualified_name for g in kept}
    return [*kept, *(c for c in written if c.qualified_name not in names)]


# Alias for callers that import the private name; ``resolve_target_symbol``
# is the public one. (history: WI-gifar)
_resolve_target_symbol = resolve_target_symbol


def _create_includes_edges(
    symbols: list[Symbol],
    module_by_name: dict[str, list[Symbol]],
    existing_edges: list[Edge],
    run: AnalysisRun,
) -> list[Edge]:
    """Create `includes` edges from ``included_modules`` metadata.

    For every class/module Symbol whose
    ``meta["included_modules"]`` lists project-internal module names,
    emit an ``edge_type="includes"`` edge with
    ``evidence_type="ast_includes"``. The Ruby analyzer extracts the
    metadata in Pass 1; this linker resolves the names to Symbols using
    the same disambiguation cascade as extends/implements.

    External module names (e.g., gem-provided ``Sidekiq::Worker``) yield
    no edge. Unlike extends/implements, where ``_create_inheritance_edges``
    mints an unresolved-external edge for an external base, no external
    ``includes`` edge is minted. (history: WI-hatip)

    Args:
        symbols: All symbols (to find candidates with included_modules meta).
        module_by_name: Multi-value module-name lookup map.
        existing_edges: Edges already present (for dedup).
        run: AnalysisRun for provenance stamping.

    Returns:
        List of NEW `includes` edges (no duplicates).
    """
    existing_edge_keys: set[tuple[str, str, str]] = {
        (e.src, e.dst, e.edge_type)
        for e in existing_edges
        if e.edge_type == "includes"
    }

    edges: list[Edge] = []

    for sym in symbols:
        if sym.kind not in ("class", "module"):
            continue
        included = sym.meta.get("included_modules", []) if sym.meta else []
        if not included:
            continue

        for module_name in included:
            # Try qualified name first, then short segment fallback.
            lookup_names = [module_name]
            if "::" in module_name:
                lookup_names.append(module_name.split("::")[-1])
            if "." in module_name:
                lookup_names.append(module_name.split(".")[-1])

            target_sym: Symbol | None = None
            is_fallback = False
            for lookup_name in lookup_names:
                resolved = resolve_target_symbol(
                    lookup_name, sym, module_by_name,
                )
                if resolved is not None:
                    target_sym, is_fallback = resolved
                    break

            if target_sym is None:
                continue  # External module — no edge.

            if target_sym.id == sym.id:
                continue  # Self-include (defensive; Ruby permits it syntactically).

            edge_key = (sym.id, target_sym.id, "includes")
            if edge_key in existing_edge_keys:
                continue

            confidence = 0.5 if is_fallback else 0.95
            edge_meta: dict[str, object] | None = (
                {"disambiguation_fallback": True} if is_fallback else None
            )
            edges.append(Edge.create(
                src=sym.id,
                dst=target_sym.id,
                edge_type="includes",
                line=sym.span.start_line if sym.span else 0,
                confidence=confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_includes",
                meta=edge_meta,
                # derived-from endpoints: the target is named by a string in the source's own meta
                derived_from=[sym.id, target_sym.id],
            ))

    return edges


def _edge_target_base_name(edge: Edge, symbol_by_id: dict[str, Symbol]) -> str | None:
    """Recover the base-class NAME an existing extends/implements edge points at.

    Used to seed the Approach-C name-dedup set so the chokepoint does not
    re-emit an external edge a per-analyzer fallback (py.py / js_ts) already
    produced. Three cases, in priority order:

    1. ``dst_ref`` populated (imported external base) -> its canonical ``name``.
    2. dst is a resolved in-tree symbol id -> that symbol's short name.
    3. dst is an unresolved sentinel id (``{lang}:external:0-0:{name}:unresolved``,
       ``dst_ref=None`` for un-imported builtins) -> the name slot parsed from
       the id (the segment before the ``:unresolved`` kind suffix).

    Returns ``None`` when the dst is a dangling reference we cannot name (an id
    that is neither in-tree nor an unresolved sentinel) — such an edge simply
    contributes no dedup name.
    """
    if edge.dst_ref is not None:
        return edge.dst_ref.name
    target = symbol_by_id.get(edge.dst)
    if target is not None:
        return target.name
    if edge.dst.endswith(":unresolved"):
        return edge.dst[: -len(":unresolved")].rsplit(":", 1)[-1]
    return None


def _canonical_base_name(base_name: str) -> tuple[str, bool]:
    """``(last segment, is_qualified)`` of a raw ``base_classes`` entry.

    Strips generics of both grammars (``Foo<T>`` and Python ``Foo[T]``), then
    takes the last dotted/scoped segment: ``unittest.TestCase`` ->
    ``("TestCase", True)``, ``Generic[T]`` -> ``("Generic", False)``.
    """
    stripped = base_name.split("<")[0].split("[")[0]
    is_qualified = ("." in stripped) or ("::" in stripped) or ("\\" in stripped)
    return re.split(r"::|\.|\\", stripped)[-1], is_qualified


def _external_base_edge(
    sym: Symbol,
    base_name: str,
    seen_base_names: set[str],
    intree_names: set[str],
    src_has_analyzer_external: bool,
    run: AnalysisRun,
) -> Edge | None:
    """Mint an unresolved-external ``extends`` edge for a dropped base (or None).

    WI-jubag Approach C: when a base resolves to no in-tree symbol, the
    chokepoint represents the relationship with an unresolved-external edge
    instead of dropping it — uniformly for every OO language. A BARE base's
    target uses the ``external`` sentinel module
    (``{lang}:external:0-0:{name}:unresolved``, ``dst_ref=None`` per the WI-huzuv
    "unidentified reference" cell), which is INV-nuzas-safe by construction: an
    ``external`` module is never a workspace prefix, so no phantom
    workspace-external node can be minted. A QUALIFIED base's target is
    ``_qualified_external_edge``'s: the written qualifier is the module
    (WI-fivor). The last segment alone named a different node whenever an
    in-tree namesake existed, and folded every ``X::Base`` into one ``Base``
    that finalize's owner_ancestry then handed to the io catalogues as the
    module key.

    Returns ``None`` (drop) when:

    - the canonical name is not a clean identifier (dynamic/garbage base);
    - a per-analyzer external fallback already OWNS this class's bare external
      bases (``src_has_analyzer_external`` and the base is not dotted/qualified)
      — py.py / js_ts already emitted them (resolving aliases to their ORIGINAL
      name, which the chokepoint cannot see), so re-minting a sentinel edge under
      the alias would double them. Only the dotted/qualified bases those
      analyzers DEFER are the chokepoint's to add for such a class; languages
      with no per-analyzer fallback (Kotlin, Ruby, ...) never set this flag, so
      the chokepoint owns all of their external bases;
    - the canonical name matches ANY in-tree symbol name (``intree_names``) — a
      base whose in-tree definition simply was not extracted as a class must not
      be turned into a false external (the conservative bias py.py's
      ``_base_module_is_in_tree`` guard also takes); or
    - an edge for this base name was already emitted for this child (an analyzer
      fallback's dotted-precise edge, or an earlier same-named base) —
      ``seen_base_names`` dedup. A qualified base is recorded there under its
      whole dotted name, so ``a.Widget`` does not suppress ``b.Widget``.

    Confidence is left EVIDENCE-DERIVED (omitted -> 0.95 via the ``ast_extends``
    seed, ADR-0039): the extends DETECTION is AST-certain; ``is_resolved=False``
    carries the unresolved target. External bases cannot be classified
    implements-vs-extends without a resolved target, so they default to
    ``extends`` (as py.py's fallback does).
    """
    canonical, is_qualified = _canonical_base_name(base_name)

    if not _CLEAN_IDENT.fullmatch(canonical):
        return None
    if src_has_analyzer_external and not is_qualified:
        return None
    if canonical in intree_names:
        return None
    if canonical in seen_base_names:
        return None
    if is_qualified:
        # The written qualifier names the target (WI-fivor), exactly as it
        # does when an in-tree namesake fails to fit it: one written base,
        # one target, whether or not the tree holds a class of that last
        # name. Recorded under the whole written name, so two qualified bases
        # sharing a last segment are two edges.
        written = base_name.split("<")[0].split("[")[0]
        if _dotted(written) in seen_base_names:
            return None
        seen_base_names.add(_dotted(written))
        return _qualified_external_edge(sym, written, canonical, run)

    seen_base_names.add(canonical)
    return Edge.create(
        src=sym.id,
        dst=f"{sym.language}:external:0-0:{canonical}:unresolved",
        edge_type="extends",
        line=sym.span.start_line if sym.span else 0,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        evidence_type="ast_extends",
        is_resolved=False,
        # INV-rukor: this edge is derived solely from the subclass symbol
        # (the base is external/unresolved, not an in-tree Symbol).
        # derived-from endpoints: the dst is a minted external placeholder; other records only count
        #   by absence
        derived_from=[sym.id],
    )


def _namespace_fit(
    name: str,
    visible: list[str],
    class_by_name: dict[str, list[Symbol]],
    interface_by_name: dict[str, list[Symbol]],
) -> tuple[list[Symbol], list[Symbol]] | None:
    """The candidates a C# BARE base can bind, by namespace visibility (WI-pivap).

    ``using System; class E : Exception`` names ``System.Exception`` or a type
    of the file's own namespace chain, never ``MyApp.Errors.Exception`` from
    ``namespace MyApp``. Candidates whose namespace (the qualified name minus
    its last segment) is visible are kept. If any candidate records no
    qualified name, nothing can be ruled out and every candidate is kept;
    ``None`` -- external -- when all record one and none is visible.
    """
    classes = class_by_name.get(name, [])
    interfaces = interface_by_name.get(name, [])
    candidates = [*classes, *interfaces]
    if not candidates or any(not c.qualified_name for c in candidates):
        return classes, interfaces
    seen = set(visible)

    def is_visible(c: Symbol) -> bool:
        return _dotted(c.qualified_name or "").rpartition(".")[0] in seen

    kept = ([c for c in classes if is_visible(c)], [c for c in interfaces if is_visible(c)])
    return kept if kept[0] or kept[1] else None


def _qualifier_fits(candidate: Symbol, qualified_base: str) -> bool | None:
    """Whether ``candidate`` can be the class ``qualified_base`` names.

    ``None`` when the candidate records no ``qualified_name`` (unknown).
    Separators are compared as one (``a::b::C`` and ``a.b.C``).

    The two names fit when either ends with the other on a segment boundary,
    because producers disagree on what ``qualified_name`` holds: C#, Java,
    Kotlin, Go and C++ include the namespace / package
    (``MyApp.Errors.Exception``), Python the in-module qualname
    (``TestCase``, ``OrderSerializer.Meta``). A namespace-qualified candidate
    is thereby checked against the qualifier (``System.Exception`` fits
    neither way), and a module-relative one keeps the name binding a dotted
    Python base always had (``pkg.testcases.TestCase`` ends with ``TestCase``).
    """
    if not candidate.qualified_name:
        return None
    qualified = _dotted(candidate.qualified_name)
    written = _dotted(qualified_base)
    return (
        qualified == written
        or qualified.endswith("." + written)
        or written.endswith("." + qualified)
    )


def _closest_fits(
    fits: list[tuple[str, Symbol]], qualified_base: str,
) -> list[tuple[str, Symbol]]:
    """Of the candidates whose qualified name fits ``qualified_base``, those
    sharing the most trailing segments with it, per language.

    ``Outer.Inner`` fits both a nested ``Outer.Inner`` and a top-level
    ``Inner`` with no package (the written name ends with it), which name
    different types: the nested one, matching two segments, is the one
    written. Ranked within each language because the inheritance binding is
    same-language (``resolve_target_symbol``): a deeper fit in another
    language must not displace this one.
    """
    written = _dotted(qualified_base).split(".")

    def depth(c: Symbol) -> int:
        return min(len(_dotted(c.qualified_name or "").split(".")), len(written))

    best: dict[str | None, int] = {}
    for _, c in fits:
        best[c.language] = max(best.get(c.language, 0), depth(c))
    return [(k, c) for k, c in fits if depth(c) == best[c.language]]


def _qualifier_fit(
    base_name: str,
    last: str,
    class_by_name: dict[str, list[Symbol]],
    interface_by_name: dict[str, list[Symbol]],
) -> tuple[list[Symbol], list[Symbol]] | None:
    """The class / interface candidates a qualified base's last segment may bind.

    Without this check ``System.Exception`` would bind any in-tree
    ``Exception``. Candidates whose qualified name fits the written base are
    kept; failing those, candidates that record NO qualified name (a plain
    name binding, kept where the producer cannot be checked). (history:
    WI-pivap mechanism B)
    ``None`` -- the base is external -- when candidates exist and every one
    records a qualified name that does not fit. With no candidates at all the
    lists come back empty and the usual external fallback applies.
    """
    found: list[tuple[str, Symbol]] = [
        ("class", c) for c in class_by_name.get(last, ())
    ] + [("interface", c) for c in interface_by_name.get(last, ())]
    if not found:
        return [], []
    verdicts = [(kind, c, _qualifier_fits(c, base_name)) for kind, c in found]
    keep = _closest_fits(
        [(k, c) for k, c, v in verdicts if v is True], base_name,
    )
    if not keep:
        keep = [(k, c) for k, c, v in verdicts if v is None]
    if not keep:
        return None
    return (
        [c for k, c in keep if k == "class"],
        [c for k, c in keep if k == "interface"],
    )


def _qualified_external_edge(
    sym: Symbol, base_name: str, last: str, run: AnalysisRun,
) -> Edge:
    """An unresolved ``extends`` edge to a qualified base no in-tree class fits.

    The qualifier is the module (``System``, ``std``, ``io``, ``java.util``):
    unlike the bare-name ``external`` sentinel, here it is written at the site.
    """
    language = sym.language or ""
    qualifier = "external"
    if base_name != last:
        # The separator BEFORE the last segment, which is not always the
        # first one written (``global::System.Exception``).
        head = base_name[: -len(last)]
        sep = next(s for s in ("::", "\\", ".") if head.endswith(s))
        qualifier = head[: -len(sep)]
        # A global-namespace root (PHP ``\\A\\B``, C# ``global::A.B``, Ruby and
        # C++ ``::A::B``) names no module of its own: dropped, so the module
        # is spelled as the import-bound form spells it
        # (``use Illuminate\\Database\\Eloquent\\Model``). Nothing left (Ruby
        # ``::Base``, PHP ``\\Exception``): no module is written, and the
        # ``external`` sentinel stands, as for a bare base.
        root = next((r for r in _GLOBAL_ROOTS if qualifier.startswith(r)), "")
        qualifier = qualifier[len(root):] or "external"
    # Otherwise a bare base no visible namespace holds: which ``using``
    # supplies it is not known, so the ``external`` sentinel module is used.
    return Edge.create(
        src=sym.id,
        dst=f"{language}:{qualifier}:0-0:{last}:unresolved",
        edge_type="extends",
        line=sym.span.start_line if sym.span else 0,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        evidence_type="ast_extends",
        is_resolved=False,
        dst_ref=(
            None if qualifier == "external"
            else ExternalRef(lang=language, module_path=qualifier, name=last)
        ),
        # derived-from endpoints: the dst is a minted external placeholder named
        #   by the source's meta; no in-tree candidate fits its qualifier
        derived_from=[sym.id],
    )


def _create_inheritance_edges(
    symbols: list[Symbol],
    class_by_name: dict[str, list[Symbol]],
    interface_by_name: dict[str, list[Symbol]],
    existing_edges: list[Edge],
    run: AnalysisRun,
) -> list[Edge]:
    """Create extends/implements edges from base_classes metadata.

    For each symbol with base_classes metadata:
    - If base is an interface in our codebase -> implements edge, unless the
      SOURCE is itself an interface/trait/protocol -> extends edge (WI-kalug)
    - If base is a class in our codebase -> extends edge
    - If base resolves to no in-tree symbol (external/stdlib) -> an
      unresolved-external ``extends`` edge (WI-jubag Approach C); see
      ``_external_base_edge`` for the guards
    - If an analyzer already connected the pair (extends OR implements) ->
      skip: one relation, one edge
    - If an analyzer already classified the base as external through the
      file's imports (an unresolved edge with an ``ExternalRef`` of the same
      name) -> skip: no in-tree lookup by name (WI-ratid)

    Uses ``resolve_target_symbol`` to disambiguate when multiple classes or
    interfaces share the same name.

    Args:
        symbols: All symbols to process
        class_by_name: Multi-value map of class name -> list of Symbol candidates
        interface_by_name: Multi-value map of interface name -> list of candidates
        existing_edges: Edges already created by analyzers
        run: Analysis run for provenance

    Returns:
        List of NEW extends/implements edges (not duplicates)
    """
    # Pairs an analyzer already connected. Keyed WITHOUT the edge type: one
    # inheritance relation is one edge. Keyed with it, an analyzer that labels
    # a pair differently from this linker (``implements`` where this linker
    # says ``extends``) would get a second, contradicting edge for the same
    # relation; the analyzer's edge stands, as for an external base.
    # (history: WI-kalug)
    existing_pairs: set[tuple[str, str]] = {
        (e.src, e.dst)
        for e in existing_edges
        if e.edge_type in ("extends", "implements")
    }

    # WI-jubag Approach C: the set of all in-tree symbol names (the in-tree
    # guard) and, per source symbol, the base names already carried by an
    # existing extends/implements edge (the name-dedup that lets the chokepoint
    # coexist with py.py's / js_ts's per-analyzer external fallbacks without
    # double-emitting).
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    # An interface definition is no definition of a class of its name: beside
    # ``interface PromiseNativeHandler`` in WebIDL, the C++ class of that name
    # is still one the tree lacks.
    intree_names: set[str] = {
        s.name for s in symbols if s.language not in INTERFACE_DEFINITION_LANGUAGES
    }
    seen_base_names_by_src: dict[str, set[str]] = {}
    # Sources whose external inheritance bases a per-analyzer fallback (py.py /
    # js_ts) already emitted — an existing unresolved (``is_resolved=False``)
    # extends/implements edge. The chokepoint defers this class's BARE external
    # bases to that analyzer (which resolves aliases the chokepoint can't) and
    # only adds the dotted/qualified bases the analyzer left behind.
    srcs_with_analyzer_external: set[str] = set()
    # WI-ratid: (source, base name) pairs an analyzer already classified as an
    # EXTERNAL base THROUGH THE FILE'S IMPORTS -- an unresolved edge carrying an
    # ``ExternalRef``. This linker has no import context, so it must not then
    # bind that base to an in-tree class that merely shares its last segment:
    # py.py classifies ``unittest.TestCase`` as external, and binding it to
    # Django's own ``TestCase`` closes an inheritance cycle that disables every
    # MRO walk under Django's test hierarchy. js_ts emits such an edge only
    # after its own name lookup found no in-tree class or interface, so this
    # lookup would find none either (read in js_ts.py, not measured).
    analyzer_external_bases: set[tuple[str, str]] = set()
    for e in existing_edges:
        if e.edge_type in ("extends", "implements"):
            name = _edge_target_base_name(e, symbol_by_id)
            if name is not None:
                seen_base_names_by_src.setdefault(e.src, set()).add(name)
            if not e.is_resolved:
                srcs_with_analyzer_external.add(e.src)
                if e.dst_ref is not None:
                    analyzer_external_bases.add((e.src, e.dst_ref.name))

    edges: list[Edge] = []
    # WI-kalug: an abstract type inherits from an abstract base; it does not
    # implement it. Registry-derived, so a new abstract kind joins the rule.
    abstract_kinds = abstract_type_kind_names()

    for sym in symbols:
        if sym.kind not in type_like_kind_names():
            continue

        base_classes = sym.meta.get("base_classes", []) if sym.meta else []
        if not base_classes:
            continue

        for base_class_name in base_classes:
            if (
                sym.id, _canonical_base_name(base_class_name)[0],
            ) in analyzer_external_bases:
                continue  # WI-ratid: the analyzer classified it, with imports.

            # Handle various naming patterns:
            # - Generic: List<int> -> List
            # - Qualified: Foo.Bar -> try Bar first, then Foo.Bar
            # - Scoped: Foo::Bar -> try Bar first
            base_name = base_class_name

            # Strip generic parameters
            if "<" in base_name:
                base_name = base_name.split("<")[0]

            # Try qualified name lookup first
            lookup_names = [base_name]

            # Add last segment for qualified names
            if "." in base_name:
                lookup_names.append(base_name.split(".")[-1])
            if "::" in base_name:
                lookup_names.append(base_name.split("::")[-1])
            if "\\" in base_name:
                # PHP ``\Foo\Bar`` (history: WI-pivap).
                lookup_names.append(base_name.split("\\")[-1])

            # Try to find the target symbol.
            #
            # Rust kind discipline (WI-zozuz BUG-03 layer 1): Rust structs and
            # enums cannot extend other structs/enums — the only inheritance-
            # like relation Rust permits is ``impl Trait for Struct``. When a
            # Rust source's base_class also matches a Rust struct of the same
            # name in another crate, falling back to the struct emits a
            # spurious extends edge (the candle/LayerNorm→Module-struct case).
            # Restrict Rust struct/enum sources to trait targets.
            rust_kind_discipline = (
                sym.language == "rust" and sym.kind in ("struct", "enum")
            )

            target_sym = None
            edge_type = None
            is_fallback = False

            # WI-pivap: a QUALIFIED base's last segment may only bind an
            # in-tree candidate the qualifier fits (see _qualifier_fit). A BARE
            # base the analyzer recorded as import-bound is checked as the
            # import's qualified name; a C# bare base against the namespaces
            # visible in its file (_namespace_fit).
            iface_lookup, class_lookup = interface_by_name, class_by_name
            hints = sym.meta or {}
            imported = (hints.get("base_class_imports") or {}).get(base_name)
            if imported and len(lookup_names) == 1:
                # An alias (PHP ``use X\\Y as Z``) names the import's class.
                lookup_names = [_dotted(imported).rpartition(".")[2]]
            if len(lookup_names) > 1 or imported:
                last = lookup_names[-1]
                written: str = base_name if len(lookup_names) > 1 else str(imported)
                fitted = _qualifier_fit(
                    written, last, class_by_name, interface_by_name,
                )
                if fitted is None:
                    edges.append(_qualified_external_edge(sym, written, last, run))
                    seen_base_names_by_src.setdefault(sym.id, set()).add(last)
                    continue
                class_lookup = {**class_by_name, last: fitted[0]}
                iface_lookup = {**interface_by_name, last: fitted[1]}
            elif hints.get("visible_namespaces"):
                fitted = _namespace_fit(
                    base_name, hints["visible_namespaces"],
                    class_by_name, interface_by_name,
                )
                if fitted is None:
                    edges.append(_qualified_external_edge(sym, base_name, base_name, run))
                    seen_base_names_by_src.setdefault(sym.id, set()).add(base_name)
                    continue
                class_lookup = {**class_by_name, base_name: fitted[0]}
                iface_lookup = {**interface_by_name, base_name: fitted[1]}

            for lookup_name in lookup_names:
                resolved = resolve_target_symbol(
                    lookup_name, sym, iface_lookup,
                )
                if resolved is not None:
                    target_sym, is_fallback = resolved
                    edge_type = (
                        "extends" if sym.kind in abstract_kinds else "implements"
                    )
                    break
                if rust_kind_discipline:
                    continue
                resolved = resolve_target_symbol(
                    lookup_name, sym, {
                        lookup_name: _generated_base_first(
                            class_lookup.get(lookup_name, []), sym,
                        ),
                    },
                )
                if resolved is not None:
                    target_sym, is_fallback = resolved
                    edge_type = "extends"
                    break

            if target_sym is None:
                # WI-jubag Approach C: represent the external/stdlib base with
                # an unresolved-external edge instead of dropping it.
                external_edge = _external_base_edge(
                    sym,
                    base_name,
                    seen_base_names_by_src.setdefault(sym.id, set()),
                    intree_names,
                    sym.id in srcs_with_analyzer_external,
                    run,
                )
                if external_edge is not None:
                    edges.append(external_edge)
                continue

            # Skip self-inheritance
            if target_sym.id == sym.id:
                continue

            # Skip if an analyzer already connected this pair (either label)
            if (sym.id, target_sym.id) in existing_pairs:
                continue

            # INV-zuhub: simple-name fallback edges carry conf <= 0.5 and
            # the disambiguation_fallback flag so consumers can filter the
            # fallback population from the precision-resolved one.
            confidence = 0.5 if is_fallback else 0.95
            edge_meta: dict[str, object] | None = (
                {"disambiguation_fallback": True} if is_fallback else None
            )

            edge = Edge.create(
                src=sym.id,
                dst=target_sym.id,
                edge_type=edge_type,
                line=sym.span.start_line if sym.span else 0,
                confidence=confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=f"ast_{edge_type}",
                meta=edge_meta,
                # derived-from endpoints: the target is named by a string in the source's own meta
                derived_from=[sym.id, target_sym.id],
            )
            edges.append(edge)

    return edges


@register_linker(
    "inheritance-linker",
    priority=15,  # Before type_hierarchy (priority 60)
    # CNF: the analyzers that actually write the two Symbol.meta keys this
    # linker reads — ``base_classes`` and ``included_modules`` — enumerated
    # from their sources, not from which languages have inheritance: "every
    # OO language with class/interface/trait/mixin constructs" is a statement
    # about programming languages, and this list is a statement about this
    # tree. ``rust``, ``dart`` and ``elixir`` are absent because they
    # contribute nothing here — rust emits ``implements`` EDGES directly (so
    # it is declared on ``type-hierarchy-linker``, which consumes those), and
    # dart/elixir write neither key. (history: WI-rasal) ``haskell`` writes
    # ``base_classes`` on ``instance`` symbols (the typeclass an instance is
    # of, for framework rows); this linker reads them and skips them, since
    # ``instance`` is not a type-like kind, and haskell's ``implements`` edge
    # is emitted by the analyzer itself.
    depends_on=[
        [
            "apex", "cpp", "csharp", "go", "groovy", "haskell", "java",
            "javascript", "kotlin", "lua", "objc", "php", "python", "ruby",
            "scala",
            "swift",
        ],
    ],
    activation=always_on_unreviewed(),
)
def link_inheritance(ctx: LinkerContext) -> LinkerResult:
    """Create extends/implements edges from base_classes metadata.

    This linker operates on ALL symbols across all languages, creating
    inheritance edges for any symbol that has base_classes metadata.
    It runs before the type_hierarchy linker which depends on these edges.

    Args:
        ctx: Linker context with symbols and run info

    Returns:
        LinkerResult with new extends/implements edges
    """
    start_time = time.time()

    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Build multi-value lookup maps (INV-015: handles name collisions)
    class_by_name, interface_by_name, module_by_name = _build_symbol_maps(
        ctx.symbols,
    )

    # Create extends/implements edges (skipping any already from analyzers)
    edges = _create_inheritance_edges(
        ctx.symbols, class_by_name, interface_by_name, ctx.edges, run,
    )

    # Also emit `includes` edges from
    # `included_modules` metadata so the inherited_calls linker can
    # walk through Ruby mixins.
    edges.extend(_create_includes_edges(
        ctx.symbols, module_by_name, ctx.edges, run,
    ))

    run.duration_ms = int((time.time() - start_time) * 1000)

    return LinkerResult(
        symbols=[],  # No new symbols
        edges=edges,
        run=run,
    )
