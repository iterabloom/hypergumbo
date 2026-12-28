# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical registry of Symbol.kind values in hypergumbo's behavior map.

Per ADR-0027, every value in the canonical registry should have
``axis="language_construct"`` — ``Symbol.kind`` names the source-language
syntactic construct that the symbol represents, with framework
participation queried from ``Symbol.meta`` and edge-shaped relationships
queried from the ``Edge`` rather than smuggled into the kind label.

This module is the single source of truth: ``scripts/generate-schema``
imports ``SYMBOL_KINDS`` to emit the per-value axis annotations of
``Symbol.kind`` (under the ``x-axis-of-values`` extension keyword). The
schema puts no ``enum`` on the field: its type is an open string.
Consumers that need a subset of kinds (for example, a "callable kinds"
filter) should call ``symbol_kinds_on_axis(...)`` rather than maintain
their own hardcoded set; the property test in
``packages/hypergumbo-core/tests/test_symbol_kinds.py`` enforces that every
hardcoded set in the codebase whose name contains ``KIND`` is a subset of this
registry, except for the names on :func:`find_axis_drift`'s explicit exclusion
list (constants of other vocabularies that only share the ``KIND`` substring,
plus one real consumer, the SCIP ``_KIND_MAP``, suppressed as a debt; each
carries its reason in a comment).

Axis taxonomy (per ADR-0027 §1):

- ``language_construct`` — ADR-0027 compliant. The value names the
  source-language syntactic construct the symbol represents (Cluster A
  in the WI-dumiz audit, plus the Cluster B/E/F/G/H promotions per the
  per-cluster audit-findings docs).
- ``pending_classification`` — deferred values still on the registry:
  the residual Cluster B / G members, the Cluster H shading/storage
  qualifiers and ``helper`` (Handlebars block helper) awaiting their
  audit, ``operation`` (registered under id-format:F3; its id-changing
  fold to ``query`` is deferred and not yet scheduled), and
  ``multimethod`` (Clojure ``defmulti``). Per-value verdicts arrive with
  each cluster's audit-findings doc.

Beyond the axis taxonomy this module also owns the **type-family** surface
(audit-findings 0018): :data:`TYPE_FAMILY_ABSTRACT` / :data:`TYPE_FAMILY_CONCRETE`,
``SymbolKindSpec.type_family``, :data:`ABSTRACT_KIND_LANGUAGES`, the query
helpers :func:`type_like_kind_names` / :func:`abstract_type_kind_names` /
:func:`is_abstract_type`, and a second registry scanner,
:func:`find_partial_abstract_family_literals`. It also owns
:func:`is_initializer`, which says whether a symbol is the code that runs on
construction: the ``constructor`` kind, or a ``method``/``function`` with its
language's reserved initializer name (``_INITIALIZER_NAMES_BY_LANGUAGE``:
python ``__init__``, javascript/typescript ``constructor``, ruby
``initialize``, php ``__construct``), or, in C++, the member named after its
class (``C::C``; ``_CLASS_NAMED_INITIALIZER_LANGUAGES``). It also owns
:data:`SOLIDITY_CALLABLE_DECLARATION_KINDS`, kept in core because both the
Solidity producer and the ``solidity_abi`` linker read it.

It also owns :func:`container_kind_names` (the nominal types plus
:data:`SCOPE_CONTAINER_KINDS`), the one set of kinds whose members are
reached through ``contains`` edges, read by the containment linker, slice and
the ``solidity_abi`` linker; and the receiver predicates:
:func:`takes_no_receiver` reads ``meta["static"]``, and
:func:`runs_on_a_value` and :func:`runs_on_the_type` say, per language,
whether a call written on a value or on the type can run such a member.

There is no ``endpoint_shape`` axis: values that name an endpoint shape
rather than a construct are not registered. Each folds to a canonical
``Symbol.kind`` plus ``Symbol.meta`` keys (see
:mod:`hypergumbo_core.axis_meta_keys`); the per-cluster audit-findings docs
(0005-0007 / 0009-0011 / 0013) give the per-value canonical /
fold-target map (WI-butol).
"""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

# These generic AST-literal helpers are shared with
# ``edge_types.find_partial_inheritance_family_literals``. They live in
# ``_literal_scan`` rather than being copied, because a fact kept in two
# homes that drift apart is the defect this very linter exists to catch
# (INV-nosoz).
from .member_names import member_owner, member_short_name
from ._literal_scan import (
    declared_linker_languages as _declared_linker_languages,
    language_guarded_line_spans as _language_guarded_line_spans,
    string_literal_members as _string_literal_members,
)


# Type-family taxonomy over the language_construct axis (audit-findings 0018).
#
# ABSTRACT means abstract *by construction* — the kind alone is enough, no
# modifier required. CONCRETE means the declaration is instantiable unless a
# modifier says otherwise, which is why ``is_abstract_type`` reads
# ``Symbol.modifiers``: audit 0018 measured that `class` names a concrete
# declaration in all 11 languages probed, and that java / csharp / php /
# scala / kotlin all record abstract-ness as ``modifiers=['abstract']``.
TYPE_FAMILY_ABSTRACT: Final[str] = "abstract_type"
TYPE_FAMILY_CONCRETE: Final[str] = "concrete_type"

# Which languages actually declare each inherently-abstract kind.
#
# Used by :func:`find_partial_abstract_family_literals` so the linter can tell
# a DEFECT from a correctly-scoped set. ``linkers/jackson_dispatch`` declares
# ``depends_on=[["java"]]`` and lists ``{class, interface, struct}``: that omits
# `trait` and `protocol` and is *right*, because no Java symbol is ever either.
# A linker like ``linkers/type_hierarchy``, which declares scala/rust/swift
# among its languages, would be wrong to omit `protocol`: Swift would lose
# dispatch.
#
# Re-evaluation trigger (R10): when an analyzer starts emitting one of these
# kinds for a language not listed here, add it — otherwise the linter goes
# quiet for that language and the omission it exists to catch becomes
# invisible again.
ABSTRACT_KIND_LANGUAGES: Final[dict[str, frozenset[str]]] = {
    "interface": frozenset({
        "java", "csharp", "go", "typescript", "javascript", "kotlin",
        "php", "dart", "webidl", "xpidl",
    }),
    "trait": frozenset({"rust", "scala", "groovy", "php"}),
    "protocol": frozenset({"ipdl", "swift", "solidity"}),
}

AXIS_LANGUAGE_CONSTRUCT: Final[str] = "language_construct"
AXIS_PENDING: Final[str] = "pending_classification"

# Retired axis name kept as a public constant for audit-findings
# validation (``hypergumbo_core.audit_findings._REGISTRIES``) and for
# downstream readers comparing against older schema versions that still
# carry it. Not in :data:`VALID_AXES` — no live spec may
# carry this axis; the property test in
# ``tests/test_symbol_kinds.py`` enforces the empty-axis invariant.
AXIS_ENDPOINT_SHAPE: Final[str] = "endpoint_shape"

VALID_AXES: Final[frozenset[str]] = frozenset({
    AXIS_LANGUAGE_CONSTRUCT,
    AXIS_PENDING,
})


@dataclass(frozen=True)
class SymbolKindSpec:
    """A single Symbol.kind value and its axis classification.

    ``type_family`` is a **taxonomy over** the ``language_construct`` axis,
    not a second axis (audit-findings 0018). ADR-0024's axis machinery is
    deliberately not invoked: no IR field changes, no value is reclassified,
    and every value keeps the axis it already had. What it adds is the
    ability to *query* a subset, which the flat axis alone cannot
    express — the ``Symbol.kind`` analogue of ``edge_types_on_axis()``.

    Leave it ``None`` for anything that is not a nominal type declaration.
    Assignment is evidence-driven: a value gets a family when a consumer
    demonstrably needs to reason about it as a type. Under-assignment is
    recoverable (add it when a consumer appears); over-assignment silently
    widens every predicate built on it.
    """

    name: str
    axis: str
    description: str
    type_family: str | None = None


SYMBOL_KINDS: Final[tuple[SymbolKindSpec, ...]] = (
    # ----------------------------------------------------------------
    # Cluster A — Pure language constructs (AXIS_LANGUAGE_CONSTRUCT).
    # Each value names a source-language syntactic construct directly.
    # ----------------------------------------------------------------
    SymbolKindSpec("function", AXIS_LANGUAGE_CONSTRUCT,
                   "Top-level function definition."),
    SymbolKindSpec("method", AXIS_LANGUAGE_CONSTRUCT,
                   "Method on a class / struct / interface."),
    SymbolKindSpec("class", AXIS_LANGUAGE_CONSTRUCT,
                   "Class declaration.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("interface", AXIS_LANGUAGE_CONSTRUCT,
                   "Interface declaration.",
                   TYPE_FAMILY_ABSTRACT),
    SymbolKindSpec("contract", AXIS_LANGUAGE_CONSTRUCT,
                   "Smart-contract declaration (Solidity / Vyper / Move). "
                   "Sibling to `class` / `interface` / `struct` — names the "
                   "source-language top-level construct directly. Producers: "
                   "`solidity.py:265` emits `add_symbol(name, \"contract\", ...)` "
                   "for `contract_declaration` AST nodes. Consumed by "
                   "`library-exports.yaml`'s `symbol_kind: ^contract$` rule "
                   "that surfaces deployable Solidity contracts as library "
                   "exports.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("modifier", AXIS_LANGUAGE_CONSTRUCT,
                   "Solidity / Vyper modifier declaration. A function "
                   "modifier is a reusable pre/post-condition block "
                   "applied to contract functions (e.g., `onlyOwner`). "
                   "Producer: `solidity.py:302` emits "
                   "`add_symbol(mod_name, \"modifier\", ...)` for "
                   "`modifier_definition` AST nodes."),
    SymbolKindSpec("struct", AXIS_LANGUAGE_CONSTRUCT,
                   "Struct / record-type declaration.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("enum", AXIS_LANGUAGE_CONSTRUCT,
                   "Enum declaration.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("union", AXIS_LANGUAGE_CONSTRUCT,
                   "Union / sum-type declaration.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("error_set", AXIS_LANGUAGE_CONSTRUCT,
                   "Zig error-set declaration. Surfaced by WI-nubuv's "
                   "inline-IfExp / non-string-Constant classifier fixes "
                   "from the function-local kind union in "
                   "hypergumbo-lang-extended1/zig.py:332. Zig errors are "
                   "a first-class language construct sibling to "
                   "`struct` / `enum` / `union`."),
    SymbolKindSpec("list", AXIS_LANGUAGE_CONSTRUCT,
                   "Smithy `list` shape — a named ordered-collection type "
                   "declaration (`list Foo { member: Bar }`). A first-class "
                   "aggregate-shape construct, sibling to the already-"
                   "registered smithy shapes `union` / `enum` / `simple_type`; "
                   "no generic collection kind exists to fold to (`type` is too "
                   "broad, `struct`/`record` are product types). Producer: "
                   "`smithy.py` `list_statement` -> `_extract_shape(..., "
                   "\"list\", ...)`. Registered per the WI-zipis producer-sweep "
                   "drain / ADR-0027 verdict (audit-findings 0015); its emit "
                   "site is a nested-closure/positional helper the literal-grep "
                   "diagnostics missed."),
    SymbolKindSpec("map", AXIS_LANGUAGE_CONSTRUCT,
                   "Smithy `map` shape — a named key->value associative-type "
                   "declaration (`map Foo { key: Bar, value: Baz }`). Sibling "
                   "aggregate shape to `list` / `union` / `enum`; not a "
                   "`struct` (associative, not fixed named members) and no "
                   "generic map/dict kind exists to fold to. Producer: "
                   "`smithy.py` `map_statement` -> `_extract_shape(..., "
                   "\"map\", ...)`. Registered per the WI-zipis drain / "
                   "ADR-0027 verdict (audit-findings 0015)."),
    SymbolKindSpec("trait", AXIS_LANGUAGE_CONSTRUCT,
                   "Trait declaration (Rust / Scala / Groovy).",
                   TYPE_FAMILY_ABSTRACT),
    SymbolKindSpec("module", AXIS_LANGUAGE_CONSTRUCT,
                   "Module declaration (the source-level construct)."),
    SymbolKindSpec("namespace", AXIS_LANGUAGE_CONSTRUCT,
                   "Namespace declaration (C++ / TypeScript / C#)."),
    SymbolKindSpec("variable", AXIS_LANGUAGE_CONSTRUCT,
                   "Variable / let / mutable binding."),
    SymbolKindSpec("constant", AXIS_LANGUAGE_CONSTRUCT,
                   "Constant / final / let-immutable binding."),
    SymbolKindSpec("const", AXIS_LANGUAGE_CONSTRUCT,
                   "Const declaration (C / C++ / Rust / JS const)."),
    SymbolKindSpec("property", AXIS_LANGUAGE_CONSTRUCT,
                   "Property declaration (Kotlin / Swift / C#)."),
    SymbolKindSpec("attribute", AXIS_LANGUAGE_CONSTRUCT,
                   "Attribute declaration (Python class attribute, etc.)."),
    SymbolKindSpec("field", AXIS_LANGUAGE_CONSTRUCT,
                   "Field declaration on a struct / class / record."),
    # Minted by the SCIP importer's DescriptorKind map. Both name a
    # source-language syntactic construct directly, which is exactly what
    # ADR-0027's axiom asks of a value, so they are registered rather than
    # folded (INV-lagot).
    SymbolKindSpec("parameter", AXIS_LANGUAGE_CONSTRUCT,
                   "Formal parameter in a callable's signature."),
    SymbolKindSpec("type_parameter", AXIS_LANGUAGE_CONSTRUCT,
                   "Generic type parameter on a type or callable "
                   "(Rust/Java/TypeScript ``<T>``)."),
    SymbolKindSpec("constructor", AXIS_LANGUAGE_CONSTRUCT,
                   "Constructor / __init__ / init method."),
    SymbolKindSpec("getter", AXIS_LANGUAGE_CONSTRUCT,
                   "Property getter accessor."),
    SymbolKindSpec("setter", AXIS_LANGUAGE_CONSTRUCT,
                   "Property setter accessor."),
    SymbolKindSpec("type", AXIS_LANGUAGE_CONSTRUCT,
                   "Type declaration (TypeScript type, Haskell type, etc.)."),
    SymbolKindSpec("type_alias", AXIS_LANGUAGE_CONSTRUCT,
                   "Type alias declaration."),
    SymbolKindSpec("typedef", AXIS_LANGUAGE_CONSTRUCT,
                   "C/C++ typedef declaration."),
    SymbolKindSpec("alias", AXIS_LANGUAGE_CONSTRUCT,
                   "Generic alias declaration."),
    SymbolKindSpec("simple_type", AXIS_LANGUAGE_CONSTRUCT,
                   "Simple-type declaration (XSD-shape)."),
    SymbolKindSpec("defined_type", AXIS_LANGUAGE_CONSTRUCT,
                   "Defined / nominal type declaration (Puppet / Coq)."),
    SymbolKindSpec("macro", AXIS_LANGUAGE_CONSTRUCT,
                   "Macro definition (Rust / C / Scheme)."),
    SymbolKindSpec("generic", AXIS_LANGUAGE_CONSTRUCT,
                   "Generic-function declaration (Common Lisp `defgeneric`). "
                   "The dispatch-declaration construct, sibling to `method` "
                   "(`defmethod`) and `function` (`defun`). Producer: "
                   "`commonlisp.py` maps `defgeneric` -> kind=\"generic\" via "
                   "its `kind_map` dict. Surfaced (and registered) when the "
                   "INV-loguk homoiconic-CC slice added the first registry-"
                   "scanned `*_KINDS` set naming it — the original ADR-0027 "
                   "Phase-1 seeding missed it because the producer emits via "
                   "`kind_map` indirection, not a literal `kind=\"generic\"` "
                   "kwarg (same literal-grep blind-spot class as `message` / "
                   "`inductive` / `theorem`)."),
    SymbolKindSpec("mixin", AXIS_LANGUAGE_CONSTRUCT,
                   "Mixin declaration (Ruby / Sass)."),
    SymbolKindSpec("extension", AXIS_LANGUAGE_CONSTRUCT,
                   "Dart `extension` declaration (`extension NumberParsing on "
                   "String { ... }`) — a top-level named construct that adds "
                   "members to an existing type without subclassing. A genuine "
                   "peer to `class` / `mixin` / `enum` (own keyword, own "
                   "`extension_declaration` AST node), NOT a `class` (defines "
                   "no new type) nor a `mixin` (Dart's distinct "
                   "`mixin_declaration` already maps to `mixin`). Producer: "
                   "`dart.py` `extension_declaration`. Registered per the "
                   "WI-zipis drain / ADR-0027 verdict (audit-findings 0015)."),
    SymbolKindSpec("record", AXIS_LANGUAGE_CONSTRUCT,
                   "Record declaration (Java 14+, Erlang, Haskell).",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("abstract", AXIS_LANGUAGE_CONSTRUCT,
                   "Abstract class / member declaration."),
    SymbolKindSpec("instance", AXIS_LANGUAGE_CONSTRUCT,
                   "Typeclass / interface instance declaration "
                   "(Haskell / Lean / PureScript `instance`, Scala 3 `given`)."),
    SymbolKindSpec("subroutine", AXIS_LANGUAGE_CONSTRUCT,
                   "Subroutine / sub declaration (Fortran / Perl)."),
    SymbolKindSpec("procedure", AXIS_LANGUAGE_CONSTRUCT,
                   "Procedure declaration (Pascal / Ada / SQL)."),
    SymbolKindSpec("filter", AXIS_LANGUAGE_CONSTRUCT,
                   "PowerShell `filter` declaration — a named callable whose "
                   "body is an implicit `process` block, run once per pipeline "
                   "object. A distinct source keyword (own tree-sitter node), "
                   "sibling to `function` / `workflow`; kept distinct like "
                   "`subroutine` / `procedure` / `generic` rather than folded "
                   "to `function`. Producer: `powershell.py` (`function_"
                   "statement` child `filter`). Registered per the WI-zipis "
                   "drain / ADR-0027 verdict (audit-findings 0015)."),
    SymbolKindSpec("workflow", AXIS_LANGUAGE_CONSTRUCT,
                   "PowerShell `workflow` declaration — a named callable "
                   "compiled to Windows Workflow Foundation (checkpoint / "
                   "suspend-resume / parallel semantics), a distinct keyword "
                   "and AST node sibling to `function` / `filter`. Kept "
                   "distinct rather than folded to `function` (same rationale "
                   "as `filter` / `generic`). Producer: `powershell.py` "
                   "(`function_statement` child `workflow`). Registered per "
                   "the WI-zipis drain / ADR-0027 verdict (audit-findings "
                   "0015)."),
    SymbolKindSpec("call_site", AXIS_LANGUAGE_CONSTRUCT,
                   "Call-expression site as a syntactic construct. Cluster E sub-case (a) "
                   "fold target per audit-findings 0010: the call expression is an AST "
                   "node worth representing as a Symbol, distinct from the relationship "
                   "captured by an Edge of edge_type='calls'. Producers that previously "
                   "emitted kind='function_call' / 'subprocess_call' / 'db_query' / "
                   "'abi_call' now emit kind='call_site' with the prior specialisation "
                   "moved to meta['call_kind']."),
    SymbolKindSpec("arrow_function", AXIS_LANGUAGE_CONSTRUCT,
                   "Arrow-function expression (JS / TS)."),
    SymbolKindSpec("object", AXIS_LANGUAGE_CONSTRUCT,
                   "Object / singleton declaration (Scala / Kotlin).",
                   TYPE_FAMILY_CONCRETE),
    # REGISTERED, not folded onto ``class``, because pony emits ``class``
    # from the same analyzer for its own class construct, so reuse would fuse
    # two constructs (the Cluster-27C apex/peer break). Registering also
    # leaves node.id and stable_id untouched, whereas a fold would change the
    # kind fed to make_doc_stable_id (ADR-0027 register-vs-fold; WI-higik).
    SymbolKindSpec("actor", AXIS_LANGUAGE_CONSTRUCT,
                   "Actor declaration (Pony): a type whose behaviours run "
                   "asynchronously on its own message queue.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("primitive", AXIS_LANGUAGE_CONSTRUCT,
                   "Primitive declaration (Pony): a type with no fields and "
                   "one instance.",
                   TYPE_FAMILY_CONCRETE),
    SymbolKindSpec("prop", AXIS_LANGUAGE_CONSTRUCT,
                   "Component prop declaration (Vue / React)."),
    SymbolKindSpec("slot", AXIS_LANGUAGE_CONSTRUCT,
                   "Component slot declaration (Vue / Svelte)."),
    SymbolKindSpec("template", AXIS_LANGUAGE_CONSTRUCT,
                   "Template declaration (C++ / Vue / Handlebars)."),
    SymbolKindSpec("directive", AXIS_LANGUAGE_CONSTRUCT,
                   "Directive declaration (Vue / Angular / GraphQL)."),
    SymbolKindSpec("declaration", AXIS_LANGUAGE_CONSTRUCT,
                   "Generic declaration (catch-all for non-categorized syntactic forms)."),
    SymbolKindSpec("keyword", AXIS_LANGUAGE_CONSTRUCT,
                   "Keyword-shaped construct (configuration languages)."),
    SymbolKindSpec("export", AXIS_LANGUAGE_CONSTRUCT,
                   "Export declaration: a shell variable marked for export "
                   "(bash) or a `package.json` `exports` entry (JSON)."),
    SymbolKindSpec("import", AXIS_LANGUAGE_CONSTRUCT,
                   "Top-level wasm-bindgen FFI import declaration. Reclassified "
                   "DEPRECATE-NO-FOLD → CANONICAL on 2026-05-07 by the indirection-"
                   "aware re-audit: the original Cluster E sub-case (b) drop verdict "
                   "in audit-findings 0010 was correct for the css.py / jsonnet.py / "
                   "astro.py / r_lang.py producers it inventoried, but Wave 6 PR 3 "
                   "(wasm_import → kind=\"import\" + meta[\"compilation_target\"]=\"wasm\") "
                   "added wasm_bindgen.py:266 as a new producer for a different "
                   "purpose — a synthetic boundary node the slicer BFS needs for "
                   "continuity. The wasm-bindgen `import` is a real top-level "
                   "construct in its source DSL, not a relabel of the imports Edge."),

    # ----------------------------------------------------------------
    # Cluster D (framework roles) — no registry entries.
    # A framework role is not a kind: producers emit the canonical kind +
    # ``meta['framework_role']=<role>``. Consult audit-findings 0013 for
    # the per-value canonical / fold-target map (WI-habut, WI-butol).
    # ----------------------------------------------------------------

    # ----------------------------------------------------------------
    # Cluster E — Edge labels masquerading as Symbol kinds.
    # Not registered: ``call`` / ``inherit`` / ``include`` / ``extends`` /
    # ``read`` / ``write`` are DEPRECATE-NO-FOLD (the relationship lives on
    # the Edge), and ``function_call`` / ``subprocess_call`` / ``db_query``
    # / ``abi_call`` fold to ``call_site`` + ``meta['call_kind']``
    # (audit-findings 0010; WI-zarov). ``reference`` remains canonical below
    # as the ObjC selector-ref / generic-use-site Symbol kind.
    # ----------------------------------------------------------------
    SymbolKindSpec("reference", AXIS_LANGUAGE_CONSTRUCT,
                   "Use-site reference (Objective-C selector_ref shape; possibly "
                   "other _ref folds). Reclassified DEPRECATE-NO-FOLD → CANONICAL "
                   "on 2026-05-07 by the indirection-aware re-audit: the original "
                   "Cluster E sub-case (b) drop verdict in audit-findings 0010 "
                   "predated Wave 5's framework-role fold, which moved selector_ref "
                   "to canonical kind=\"reference\" + meta[\"framework_role\"]=\"selector_ref\" "
                   "at swift_objc.py:167 per audit-findings 0011's _ref shape "
                   "disposition. The (separate, defunct) json_config.py shape-2 "
                   "redesign that the original verdict referenced was for the "
                   "tsconfig case and has been resolved by Wave 6 PR 3."),

    # ----------------------------------------------------------------
    # Cluster F — Component / UI references.
    # ``component_ref`` is DEPRECATE-NO-FOLD per audit-findings 0011
    # (the relationship is captured by the imports Edge with the
    # file-shape Symbol as src; no replacement Symbol kind; WI-mihiz).
    # ``component`` remains canonical below.
    # ----------------------------------------------------------------
    SymbolKindSpec("component", AXIS_LANGUAGE_CONSTRUCT,
                   "Component declaration (Vue / Svelte / Astro / React)."),
    SymbolKindSpec("view", AXIS_LANGUAGE_CONSTRUCT,
                   "View declaration (MVC / template languages)."),

    # ----------------------------------------------------------------
    # Cluster B — File-shape entities.
    # CANONICAL per audit-findings 0005 (WI-runod): build-DSL /
    # source-language top-level constructs (CMake, Meson, COBOL, Pascal,
    # Fortran, VHDL declarations) are language-level constructs in their
    # own tongue. Test 4 (mechanism vs. category) confirms each names a
    # *category* of source-language construct, not a *mechanism*
    # qualifier. Test 1 (property derivability) does not fire — none is
    # derivable from another field. Of the other Cluster B values, ``bin``
    # stays on AXIS_PENDING and the rest fold (see below).
    # ----------------------------------------------------------------
    SymbolKindSpec("file", AXIS_LANGUAGE_CONSTRUCT,
                   "File-shape symbol — top-level file declaration in build / "
                   "source DSLs. CANONICAL per audit-findings 0005."),
    SymbolKindSpec("library", AXIS_LANGUAGE_CONSTRUCT,
                   "Library declaration (CMake `add_library`, Meson `library`, "
                   "Cargo `[lib]`, etc.). CANONICAL per audit-findings 0005."),
    SymbolKindSpec("package", AXIS_LANGUAGE_CONSTRUCT,
                   "Package declaration (CMake `find_package`, VHDL `package`, "
                   "Go `package`, JS `package.json` synthesis, etc.). "
                   "CANONICAL per audit-findings 0005."),
    SymbolKindSpec("executable", AXIS_LANGUAGE_CONSTRUCT,
                   "Executable declaration (CMake `add_executable`, Meson "
                   "`executable`). CANONICAL per audit-findings 0005."),
    SymbolKindSpec("program", AXIS_LANGUAGE_CONSTRUCT,
                   "Program declaration (Fortran `PROGRAM`, COBOL `PROGRAM-ID`, "
                   "Pascal `program`). CANONICAL per audit-findings 0005."),
    SymbolKindSpec("project", AXIS_LANGUAGE_CONSTRUCT,
                   "Project declaration (Meson `project()`, .csproj root, "
                   "etc.). CANONICAL per audit-findings 0005."),
    # FOLDs per audit-findings 0005, so not registered: ``module_file``,
    # ``component_file``, ``npm_package``, ``composer_package``,
    # ``main_entry``, ``library_export``, ``export_entry``,
    # ``wasm_module``, ``wasm_import``, ``tsconfig``, ``script``.
    # Each fold target is the canonical Cluster A construct above; the
    # framework / ecosystem qualifier lives in ``Symbol.meta`` under
    # the named axis key (``module_system``, ``component_framework``,
    # ``package_ecosystem``, ``entry_role``, etc.).
    SymbolKindSpec("bin", AXIS_PENDING,
                   "Binary executable symbol. Pending cluster-B audit."),

    # ----------------------------------------------------------------
    # Cluster G — Build / config-shape.
    # CANONICAL per audit-findings 0006; cluster-G values still awaiting
    # audit sit on AXIS_PENDING further down.
    # ----------------------------------------------------------------
    SymbolKindSpec("test", AXIS_LANGUAGE_CONSTRUCT,
                   "Test-case symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("target", AXIS_LANGUAGE_CONSTRUCT,
                   "Build-target symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("special_target", AXIS_LANGUAGE_CONSTRUCT,
                   "Make special-target symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("recipe", AXIS_LANGUAGE_CONSTRUCT,
                   "Make recipe symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("env_var", AXIS_LANGUAGE_CONSTRUCT,
                   "Environment variable symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("build_arg", AXIS_LANGUAGE_CONSTRUCT,
                   "Build argument symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("exposed_port", AXIS_LANGUAGE_CONSTRUCT,
                   "Container exposed-port symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("stage", AXIS_LANGUAGE_CONSTRUCT,
                   "Build / pipeline stage. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("requirement", AXIS_LANGUAGE_CONSTRUCT,
                   "Requirement / pip requirement. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("setting", AXIS_LANGUAGE_CONSTRUCT,
                   "Setting / option symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("derivation", AXIS_LANGUAGE_CONSTRUCT,
                   "Nix derivation symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("dependency", AXIS_LANGUAGE_CONSTRUCT,
                   "Dependency entry. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("addtask", AXIS_LANGUAGE_CONSTRUCT,
                   "BitBake addtask symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("task", AXIS_LANGUAGE_CONSTRUCT,
                   "Generic task symbol. CANONICAL per audit-findings 0006."),
    SymbolKindSpec("trigger", AXIS_LANGUAGE_CONSTRUCT,
                   "Pipeline / DB trigger symbol. CANONICAL per audit-findings 0006."),

    # ----------------------------------------------------------------
    # Cluster H — Domain-specific long tail.
    # CANONICAL per audit-findings 0007; cluster-H values still awaiting
    # audit sit on AXIS_PENDING further down.
    # ----------------------------------------------------------------
    SymbolKindSpec("section", AXIS_LANGUAGE_CONSTRUCT,
                   "Section symbol (markdown / config). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("paragraph", AXIS_LANGUAGE_CONSTRUCT,
                   "Paragraph symbol (markdown / docs). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("code_block", AXIS_LANGUAGE_CONSTRUCT,
                   "Code-block symbol (markdown). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("diagram", AXIS_LANGUAGE_CONSTRUCT,
                   "Diagram symbol (mermaid / graphviz). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("plot", AXIS_LANGUAGE_CONSTRUCT,
                   "Plot symbol (notebook / R). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("yield", AXIS_LANGUAGE_CONSTRUCT,
                   "Yield-statement symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("for_loop", AXIS_LANGUAGE_CONSTRUCT,
                   "For-loop symbol (control-flow). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("conditional", AXIS_LANGUAGE_CONSTRUCT,
                   "Conditional-statement symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("block", AXIS_LANGUAGE_CONSTRUCT,
                   "Block symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("prefix", AXIS_LANGUAGE_CONSTRUCT,
                   "Prefix symbol (URI / namespace). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("base", AXIS_LANGUAGE_CONSTRUCT,
                   "Base symbol (XML / OWL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("query", AXIS_LANGUAGE_CONSTRUCT,
                   "Query symbol (GraphQL / SQL operation). CANONICAL per audit-findings 0007."),
    # GraphQL operation siblings of `query`/`fragment`, omitted by
    # audit-findings 0007 and registered per id-format:F3. The GraphQL
    # analyzer (hypergumbo_lang_common/graphql.py) emits Symbol.kind ==
    # the operation_type child (query / mutation / subscription) for an
    # operation_definition node. The anonymous-operation fallback
    # ("operation") is parked on AXIS_PENDING below.
    SymbolKindSpec("mutation", AXIS_LANGUAGE_CONSTRUCT,
                   "Mutation symbol (GraphQL operation). Top-level construct, "
                   "sibling to query/fragment (audit-findings 0007 omission; "
                   "registered per id-format:F3)."),
    SymbolKindSpec("subscription", AXIS_LANGUAGE_CONSTRUCT,
                   "Subscription symbol (GraphQL operation). Top-level construct, "
                   "sibling to query/fragment (audit-findings 0007 omission; "
                   "registered per id-format:F3)."),
    # GraphQL type-system sibling of type/input/interface/enum/union, all
    # six of which the GraphQL analyzer emits from one `type_kinds` dict
    # (graphql.py `_process_graphql_tree`). Because the emit is
    # dict-indirected, only the L3 walker's `MAP[k]` resolution sees it
    # (WI-zigih). Registered, not folded: `scalar Date` is its own GraphQL
    # construct, and `type` is already taken by `object_type_definition`
    # in that same dict — conflating them would fuse two distinct
    # constructs (ADR-0027 apex/peer).
    SymbolKindSpec("scalar", AXIS_LANGUAGE_CONSTRUCT,
                   "Scalar type-definition symbol (GraphQL `scalar Date`). "
                   "Top-level type-system construct, sibling to "
                   "type/input/interface/enum/union (audit-findings 0007 "
                   "omission, surfaced by the WI-zigih dict-indirection gate)."),
    SymbolKindSpec("entry", AXIS_LANGUAGE_CONSTRUCT,
                   "Entry symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("entity", AXIS_LANGUAGE_CONSTRUCT,
                   "Entity symbol (DSL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("architecture", AXIS_LANGUAGE_CONSTRUCT,
                   "Architecture symbol (VHDL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("participant", AXIS_LANGUAGE_CONSTRUCT,
                   "Participant symbol (mermaid). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("state", AXIS_LANGUAGE_CONSTRUCT,
                   "State symbol (state-machine DSL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("fragment", AXIS_LANGUAGE_CONSTRUCT,
                   "Fragment symbol (GraphQL / template). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("partial", AXIS_LANGUAGE_CONSTRUCT,
                   "Partial symbol (template). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("provider", AXIS_LANGUAGE_CONSTRUCT,
                   "Provider symbol (Terraform / DI). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("local", AXIS_LANGUAGE_CONSTRUCT,
                   "Local symbol (Terraform local). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("style_block", AXIS_LANGUAGE_CONSTRUCT,
                   "Style-block symbol (Vue / scoped CSS). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("permission", AXIS_LANGUAGE_CONSTRUCT,
                   "Permission symbol (k8s / Solidity). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("keyframes", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS @keyframes symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("media", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS @media symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("font_face", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS @font-face symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("class_selector", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS class selector symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("id_selector", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS id selector symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("rule_set", AXIS_LANGUAGE_CONSTRUCT,
                   "CSS / shader rule-set symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("subdirectory", AXIS_LANGUAGE_CONSTRUCT,
                   "Subdirectory pseudo-symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("table", AXIS_LANGUAGE_CONSTRUCT,
                   "Table symbol (SQL / TOML / Markdown). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("table_array", AXIS_LANGUAGE_CONSTRUCT,
                   "TOML table-array symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("link", AXIS_LANGUAGE_CONSTRUCT,
                   "Link symbol (markdown / yaml-anchor). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("label", AXIS_LANGUAGE_CONSTRUCT,
                   "Label symbol (assembly / k8s). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("command", AXIS_LANGUAGE_CONSTRUCT,
                   "Command symbol (shell / Cobra). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("environment", AXIS_LANGUAGE_CONSTRUCT,
                   "Environment symbol (LaTeX / shell). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("binding", AXIS_LANGUAGE_CONSTRUCT,
                   "Binding symbol (DSL / DI). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("operator", AXIS_LANGUAGE_CONSTRUCT,
                   "TLA+ operator definition (`Op(x) == ...`) — the primary "
                   "TLA+ definitional construct, walked alongside `theorem` / "
                   "`assumption`. Producer: `tlaplus.py` `operator_definition` "
                   "via the nested `add_symbol(...)` helper (a literal-grep "
                   "blind-spot, same class as `message` / `generic`). "
                   "Registered per the WI-zipis drain / ADR-0027 verdict "
                   "(audit-findings 0015)."),
    SymbolKindSpec("assumption", AXIS_LANGUAGE_CONSTRUCT,
                   "TLA+ `ASSUME` declaration — a named top-level assumption / "
                   "axiom, sibling to `theorem` / `operator`. Producer: "
                   "`tlaplus.py` `assumption` node via nested `add_symbol`. "
                   "Registered per the WI-zipis drain / ADR-0027 verdict "
                   "(audit-findings 0015)."),
    SymbolKindSpec("id", AXIS_LANGUAGE_CONSTRUCT,
                   "Id symbol (k8s / DSL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("source", AXIS_LANGUAGE_CONSTRUCT,
                   "Source symbol (data-flow / shell). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("port", AXIS_LANGUAGE_CONSTRUCT,
                   "Port symbol (k8s / VHDL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("output", AXIS_LANGUAGE_CONSTRUCT,
                   "Output symbol (Terraform / shader). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("input", AXIS_LANGUAGE_CONSTRUCT,
                   "Input symbol (Terraform / shader). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("value", AXIS_LANGUAGE_CONSTRUCT,
                   "Value symbol (key-value DSLs). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("pattern", AXIS_LANGUAGE_CONSTRUCT,
                   "Pattern symbol (DSL / regex). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("subscript", AXIS_LANGUAGE_CONSTRUCT,
                   "Subscript symbol (Swift / Python __getitem__). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("signal", AXIS_LANGUAGE_CONSTRUCT,
                   "Signal symbol (VHDL / Verilog / Qt). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("message", AXIS_LANGUAGE_CONSTRUCT,
                   "Protobuf ``message`` declaration (``proto.py:296``). "
                   "CANONICAL per audit-findings 0007 (reclassified Wave 6 "
                   "PR 4 — the original DEPRECATE-NO-FOLD verdict was a "
                   "literal-grep blind-spot miss; ``proto.py`` emits via "
                   "``_make_proto_symbol(..., 'message', ...)`` indirection)."),
    SymbolKindSpec("data", AXIS_LANGUAGE_CONSTRUCT,
                   "Data symbol (Terraform data block). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("resource", AXIS_LANGUAGE_CONSTRUCT,
                   "Resource symbol (Terraform / k8s). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("event", AXIS_LANGUAGE_CONSTRUCT,
                   "Event symbol (DSL / Solidity). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("protocol", AXIS_LANGUAGE_CONSTRUCT,
                   "Protocol symbol (Swift / Solidity / DSL). CANONICAL per audit-findings 0007.",
                   TYPE_FAMILY_ABSTRACT),
    SymbolKindSpec("index", AXIS_LANGUAGE_CONSTRUCT,
                   "Index symbol (SQL / DSL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("node", AXIS_LANGUAGE_CONSTRUCT,
                   "Node symbol (k8s / DSL). CANONICAL per audit-findings 0007."),
    SymbolKindSpec("inductive", AXIS_LANGUAGE_CONSTRUCT,
                   "Lean ``inductive`` type declaration (``lean.py:391``). "
                   "CANONICAL per audit-findings 0007 (reclassified Wave 6 "
                   "PR 4 — the original DEPRECATE-NO-FOLD verdict was a "
                   "literal-grep blind-spot miss; ``lean.py`` emits via "
                   "``add_symbol(..., 'inductive')`` indirection)."),
    SymbolKindSpec("theorem", AXIS_LANGUAGE_CONSTRUCT,
                   "Theorem-prover top-level construct (Lean theorems and "
                   "lemmas at ``lean.py:355,368``; TLA+ theorems at "
                   "``tlaplus.py:286``). CANONICAL per audit-findings 0007 "
                   "(reclassified Wave 6 PR 4 — the original DEPRECATE-NO-FOLD "
                   "verdict was a literal-grep blind-spot miss; both producers "
                   "emit via ``add_symbol(..., 'theorem')`` indirection)."),
    SymbolKindSpec("playbook", AXIS_LANGUAGE_CONSTRUCT,
                   "Ansible playbook symbol. CANONICAL per audit-findings 0007."),
    SymbolKindSpec("external_symbol", AXIS_LANGUAGE_CONSTRUCT,
                   "IR-pipeline boundary pseudo-symbol — emitted by "
                   "``create_boundary_nodes`` (``ir.py:959``) for every "
                   "edge endpoint that doesn't resolve to a real Symbol "
                   "(stdlib calls, npm imports, third-party constructors). "
                   "CANONICAL per audit-findings 0007 §\"Diagnostic findings "
                   "#3\" (Wave 6 PR 6 reclassification): structurally a "
                   "top-level construct in the IR pipeline's own DSL, "
                   "parallel to other Cluster H domain-DSL constructs "
                   "(``playbook``, ``participant``, …). Consumers query "
                   "boundary status via ``is_external_boundary(sym)`` "
                   "(meta-key based), so this kind is a label not a "
                   "discriminator — promotion does not change consumer "
                   "behavior."),

    # ----------------------------------------------------------------
    # Assignment-form producer kinds
    # ----------------------------------------------------------------
    # Producers assign these via ``kind = "<literal>"`` inside a function
    # rather than passing a literal kwarg; the L3 producer-coherence
    # linter's function-local assignment trace finds them (WI-nubuv).
    # All are real language-level kinds, registered AXIS_PENDING for the
    # Cluster-G / Cluster-H audits.
    SymbolKindSpec("binary", AXIS_PENDING,
                   "Cargo `[[bin]]` target kind. "
                   "Pending cluster-G audit."),
    SymbolKindSpec("benchmark", AXIS_PENDING,
                   "Cargo `[[bench]]` target kind. "
                   "Pending cluster-G audit."),
    SymbolKindSpec("example", AXIS_PENDING,
                   "Cargo `[[example]]` target kind. "
                   "Pending cluster-G audit."),
    SymbolKindSpec("workspace", AXIS_PENDING,
                   "Cargo `[workspace]` table kind. "
                   "Pending cluster-G audit."),
    SymbolKindSpec("handler", AXIS_PENDING,
                   "Ansible playbook handler. Pending cluster-G audit."),
    SymbolKindSpec("pattern_rule", AXIS_PENDING,
                   "Make pattern-rule target. Pending cluster-G audit."),
    SymbolKindSpec("helper", AXIS_PENDING,
                   "Handlebars block helper (non-builtin). "
                   "Pending cluster-H audit."),
    SymbolKindSpec("uniform", AXIS_PENDING,
                   "Shader uniform binding (GLSL / WGSL). "
                   "Pending cluster-H audit."),
    SymbolKindSpec("varying", AXIS_PENDING,
                   "GLSL varying qualifier (legacy interpolation). "
                   "Pending cluster-H audit."),
    SymbolKindSpec("private", AXIS_PENDING,
                   "WGSL `var<private>` address space. "
                   "Pending cluster-H audit."),
    SymbolKindSpec("storage", AXIS_PENDING,
                   "WGSL `var<storage>` address space. "
                   "Pending cluster-H audit."),
    SymbolKindSpec("workgroup", AXIS_PENDING,
                   "WGSL `var<workgroup>` address space. "
                   "Pending cluster-H audit."),
    SymbolKindSpec("operation", AXIS_PENDING,
                   "Anonymous GraphQL operation fallback (graphql.py op_type "
                   "default when an operation_definition has no operation_type "
                   "child). Semantically an anonymous query; pending the "
                   "producer fold to `query` (id-changing, deferred to v6). "
                   "Registered per id-format:F3."),

    # ----------------------------------------------------------------
    # A value read back through a returned tuple
    # ----------------------------------------------------------------
    # clojure.py chooses ``kind`` from ``_is_def_form``'s dict of
    # ``(kind, visibility)`` tuples and unpacks the returned tuple
    # (``kind, visibility = def_info``); value_flow follows that unpack
    # rather than treating it as an escape of ``def_info`` (WI-lijaz).
    # Registered AXIS_PENDING like the assignment-form kinds above, for the
    # per-cluster audit.
    SymbolKindSpec("multimethod", AXIS_PENDING,
                   "Clojure ``defmulti``: a multimethod, the dispatch function "
                   "whose implementations are the ``defmethod`` forms (kind "
                   "``method``). Pending classification: a language construct "
                   "on its face; the audit decides whether it stays distinct "
                   "from ``function``."),
)


def all_symbol_kind_names() -> frozenset[str]:
    """Return every canonical Symbol.kind name."""
    return frozenset(spec.name for spec in SYMBOL_KINDS)


def symbol_kinds_on_axis(axis: str) -> tuple[SymbolKindSpec, ...]:
    """Return all Symbol.kind specs whose axis equals *axis*.

    Use this in place of hardcoded sets like
    ``_CALLABLE_KINDS = {"function", "method", "fn", "proc"}``: query
    by axis (or by another property) instead of enumerating values, so
    new specs that match the axis are picked up automatically.
    """
    return tuple(spec for spec in SYMBOL_KINDS if spec.axis == axis)


def find_symbol_kind(name: str) -> SymbolKindSpec | None:
    """Look up a Symbol.kind spec by name; return None if not registered."""
    for spec in SYMBOL_KINDS:
        if spec.name == name:
            return spec
    return None


SOLIDITY_CALLABLE_DECLARATION_KINDS: Final[frozenset[str]] = frozenset({
    "function",
    "method",
    "constructor",
})
"""Kinds a Solidity ``function``/``constructor`` declaration can carry.

Lives here, in core, because it has **two readers in different packages**:
the producer (``hypergumbo_lang_extended1.solidity``) and the Solidity ABI
linker (``hypergumbo_core.linkers.solidity_abi``). INV-lapas changed the
producer to emit ``method`` for contract members while the ABI linker still
read ``("function", "constructor")``, and the linker silently stopped
minting call-site nodes — **1,250 of them on openzeppelin-contracts, taking
6,689 resolved call edges with them**. Nothing failed; the count just
dropped, and it was caught by re-running the corpus rather than by reading
the diff.

A constant duplicated across a package boundary drifts into a terminal
rather than into CI, so the two readers share this one instead.
"""


def type_like_kind_names() -> frozenset[str]:
    """Every kind that declares a nominal type (abstract or concrete).

    Use in place of literals like ``("class", "interface", "struct",
    "trait")``, which drift independently and silently omit members —
    ``protocol`` most often (audit-findings 0018).
    """
    return frozenset(
        spec.name for spec in SYMBOL_KINDS if spec.type_family is not None
    )


#: Kinds that hold members through ``contains`` edges without declaring a
#: nominal type (WI-totam): a ``file``, a ``module``, a ``type`` declaration
#: (nim/go: its fields and methods), an ``instance`` (Haskell/Lean/PureScript
#: instances, the Scala 3 ``given`` owner), a proto ``message`` (nested
#: messages and fields) and a solidity ``library`` (per-kind evidence:
#: WI-sakug, WI-pujiz, INV-hojus).
#: ``namespace`` / ``package`` / ``program`` are not listed: no analyzer roots
#: members under them today, and adding one changes the containment graph,
#: which wants its own measurement.
SCOPE_CONTAINER_KINDS: Final[frozenset[str]] = frozenset({
    "file", "module", "type", "instance", "message", "library",
})


def container_kind_names() -> frozenset[str]:
    """Every kind whose members a slice reaches through ``contains`` edges.

    Derived, not listed: the nominal types (:func:`type_like_kind_names`) plus
    :data:`SCOPE_CONTAINER_KINDS`, so a newly registered type kind is a
    container without anyone editing a consumer. The ONE set the containment
    linker (which kinds own members) and slice (which entries expand to their
    members) read. Separate copies drift: a slice set that lacks a container
    kind (``object``, ``contract``, ``type``, ``instance``, ``record``,
    ``union``, ...) returns only the entry itself when a slice enters one.
    ``variable`` is out: a Go variable has no members. ``external_symbol`` is
    out: it stands for code outside the project.
    """
    return type_like_kind_names() | SCOPE_CONTAINER_KINDS


def abstract_type_kind_names() -> frozenset[str]:
    """Kinds that are abstract *by construction* — no modifier needed.

    ``class`` is deliberately absent: audit 0018 measured that it names a
    concrete declaration in every language probed. For the "is this thing
    abstract?" question that spans both, use :func:`is_abstract_type`.
    """
    return frozenset(
        spec.name
        for spec in SYMBOL_KINDS
        if spec.type_family == TYPE_FAMILY_ABSTRACT
    )


# Which contained member is "the code that runs on construction" (INV-rolok).
#
# TWO MECHANISMS, because the analyzers genuinely disagree and neither is
# wrong. java / csharp / apex / pony mint a dedicated ``constructor`` kind --
# whose registry entry above already reads "Constructor / __init__ / init
# method" -- so for them the KIND is the whole signal. python and js_ts emit
# the initializer as an ordinary ``method`` (``X.__init__`` /
# ``X.constructor`` arrive as kind="method"), so for them the NAME is the
# only signal there is.
#
# SCOPED PER LANGUAGE, NOT A GLOBAL BLOCKLIST. A python method named
# ``constructor`` is an ordinary method and a javascript one named
# ``__init__`` is too; an unscoped table would silently confer construction
# reachability on both. Every entry here is a LANGUAGE fact (the keyword or
# dunder the language itself reserves), not an analyzer convention, so it
# cannot drift with an emitter.
#
# KNOWN GAP, stated rather than papered over: dart names a constructor after
# its class (``Widget.Widget``, plus named constructors ``Widget.named``), so
# no fixed name can identify it and dart is absent from this table. It needs
# either a ``constructor`` kind from the analyzer or an owner-name comparison;
# filed rather than guessed.
_INITIALIZER_NAMES_BY_LANGUAGE: Final[dict[str, frozenset[str]]] = {
    "python": frozenset({"__init__"}),
    "javascript": frozenset({"constructor"}),
    "typescript": frozenset({"constructor"}),
    "ruby": frozenset({"initialize"}),
    "php": frozenset({"__construct"}),
}

#: Languages whose constructor is named after its class: C++ ``C::C``,
#: ``OnlineStream::Impl::Impl``. No fixed name can identify it, so it is a
#: member whose short name equals its owner's short name (template arguments
#: aside: ``V<T>::V``). A destructor ``C::~C`` is not an initializer -- it runs
#: on destruction, which no construction edge names -- as Swift's ``deinit``
#: (a ``method`` ``Type.deinit``) is not one either.
_CLASS_NAMED_INITIALIZER_LANGUAGES: Final[frozenset[str]] = frozenset({"cpp"})

#: Kinds that can carry an initializer NAME. A ``class`` is never its own
#: initializer, which matters because the caller walks ``contains`` edges out
#: of a class and would otherwise be able to loop one back onto itself.
_NAME_BEARING_INITIALIZER_KINDS: Final[frozenset[str]] = frozenset({
    "method", "function",
})


def is_initializer(kind: str, name: str, language: str) -> bool:
    """Return True iff this symbol is the code that runs on construction.

    Answers the question a construction edge raises but does not settle: an
    ``instantiates`` edge says an object was created, and on the analyzers
    that land it on the CLASS node (py / js_ts / dart) the initializer is
    reached only by asking which contained member this predicate selects.

    ``name`` is split with :func:`member_names.member_short_name` rather than
    a local ``rsplit`` -- ruby spells the member ``Widget#initialize`` and the
    separator vocabulary has exactly one home (INV-tihim).
    """
    if kind == "constructor":
        return True
    if kind not in _NAME_BEARING_INITIALIZER_KINDS:
        return False
    if language in _CLASS_NAMED_INITIALIZER_LANGUAGES:
        owner = member_owner(name)
        return owner is not None and (
            member_short_name(owner).split("<", 1)[0] == member_short_name(name)
        )
    return member_short_name(name) in _INITIALIZER_NAMES_BY_LANGUAGE.get(
        language, frozenset(),
    )


#: Languages whose call written on a value (``v.f()``) runs only a member
#: that takes its receiver, and whose analyzer records one that does not as
#: ``meta["static"]``: Rust (an associated function is called by its path) and
#: Swift (a ``static`` / ``class`` member is called on the type).
_A_VALUE_RUNS_ONLY_WHAT_TAKES_A_RECEIVER: Final[frozenset[str]] = frozenset({"rust", "swift"})

#: Languages whose call written on the type (``T.f()``) runs only a member
#: that takes no receiver: Swift (a type member; an initialiser is not a
#: member this rule judges). Rust's path call (``Type::f(..)``) runs either.
_THE_TYPE_RUNS_ONLY_WHAT_TAKES_NO_RECEIVER: Final[frozenset[str]] = frozenset({"swift"})


def takes_no_receiver(meta: Mapping[str, object] | None) -> bool:
    """Does a member with ``meta`` take no receiver: the registered
    ``meta["static"]``, which the Apex analyzer writes for a ``static``
    method or field, the Hack analyzer on every method (``False`` too), the
    Rust analyzer for an associated function and the Swift analyzer for a
    ``static`` / ``class`` member. The ONE reader of the fact; which calls may run such a member is each
    language's statement (:func:`runs_on_a_value`, :func:`runs_on_the_type`).
    """
    return (meta or {}).get("static") is True


def runs_on_a_value(language: str, meta: Mapping[str, object] | None) -> bool:
    """Can a call written on a value (``v.f()``) run a member of ``language``
    with ``meta``?

    Not one that takes no receiver (:func:`takes_no_receiver`) in Rust, whose
    method-call syntax looks only among functions that take their receiver
    (diesel's ``fn execute(query: Self, conn)`` is called by its path,
    ``Type::f(..)``), nor in Swift, where a type member is called on the type.
    Every other language: yes, a static member included (Java runs one called
    on an instance). Asked for Rust by the analyzer's in-file bind, the
    inherited-calls pass and the single-holder name step, where a stub's
    ``call_construct`` ``"method"`` says the call is on a value; asked for
    Swift by ``overload_arity.reaches``, where the stub's typed receiver says
    so (a Swift ``T.m()`` stub is a ``"method"`` construct too, so a caller
    must not read ``call_construct`` as "on a value" for Swift).
    """
    return not (
        language in _A_VALUE_RUNS_ONLY_WHAT_TAKES_A_RECEIVER and takes_no_receiver(meta)
    )


def runs_on_the_type(language: str, meta: Mapping[str, object] | None) -> bool:
    """Can a call written on the type (``T.f()``) run a member of ``language``
    with ``meta``? In Swift only one that takes no receiver
    (:func:`takes_no_receiver`); in Rust (a path call runs a method or an
    associated function) and every other language: yes."""
    return language not in _THE_TYPE_RUNS_ONLY_WHAT_TAKES_NO_RECEIVER or takes_no_receiver(meta)


def is_abstract_type(kind: str, modifiers: Sequence[str] = ()) -> bool:
    """Is a symbol of *kind* with *modifiers* an abstract type?

    True for the inherently-abstract kinds, and for a concrete type kind
    whose declaration carries the ``abstract`` modifier (java / csharp /
    php / scala / kotlin all record it there).

    The ``type_like`` guard is load-bearing rather than defensive: an
    abstract *method* also carries ``modifiers=['abstract']`` — kotlin emits
    exactly that — so a bare ``"abstract" in modifiers`` check would
    classify members as types.

    Known gap, tracked separately: typescript and cpp do not populate the
    modifier at all, so their abstract classes read as concrete here. That
    is a producer gap, not a predicate gap — this function is correct as
    soon as they emit it.
    """
    spec = find_symbol_kind(kind)
    if spec is None or spec.type_family is None:
        return False
    if spec.type_family == TYPE_FAMILY_ABSTRACT:
        return True
    return "abstract" in modifiers


def _collection_string_members(node: ast.AST) -> set[str]:
    """Every string literal anywhere inside a collection literal."""
    return {
        sub.value
        for sub in ast.walk(node)
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
    }


def _enclosing_collection_covers(
    node: ast.AST, parents: dict[ast.AST, ast.AST], full: frozenset[str]
) -> bool:
    """Is this literal one ROW of a collection that covers the whole family?

    A 1:1 translation table maps one foreign name to one local kind per row::

        ("Trait", "trait"),
        ("Interface", "interface"),
        ("Protocol", "protocol"),

    Read a row at a time, every one of those "omits" the other two, and the
    per-literal rule flags all three -- which is backwards, because together
    they are the most complete mapping the family admits. The rule, as
    :func:`find_partial_abstract_family_literals` states it, is whether the
    *enumeration* covers the family, and a row is not an enumeration.

    The trade-off, stated rather than hidden: a genuinely partial literal
    nested inside a large collection that happens to mention all three kinds
    elsewhere is not flagged. That is a real loss of resolution, and it is
    the cost of not flagging every bijection in the tree. The audit-0018
    defect itself is still caught -- ``("class", "interface", "struct",
    "trait")`` sits in no collection containing ``protocol``, so it fails.
    """
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, (ast.Tuple, ast.List, ast.Set, ast.Dict)):
            if full <= _collection_string_members(cur):
                return True
        cur = parents.get(cur)
    return False


def find_partial_abstract_family_literals(repo_root: Path) -> list[str]:
    """Find language-agnostic literals that enumerate PART of the abstract family.

    The defect audit 0018 measured: a consumer writes
    ``("class", "interface", "struct", "trait")``, omits ``protocol``, and
    Swift silently loses interface dispatch. The rule enforced here is
    "enumerate all or none" — a complete literal is allowed (the resolver is
    preferred but a complete set is not the bug), a partial one is not.

    Three exemptions, all principled:

    * ``packages/hypergumbo-lang-*`` — a per-language analyzer's incomplete
      set is *correct*; Java has no traits, Swift no interfaces.
    * an expression guarded by a ``language`` comparison in the same boolean
      expression (``s.language == "graphql" and s.kind in (...)``), which is
      a per-language predicate that merely lives in core.
    * a module whose ``@register_linker(depends_on=...)`` languages cannot
      produce the missing kind — see :data:`ABSTRACT_KIND_LANGUAGES`. This is
      what separates a Java-only framework linker (correct to omit `trait`)
      from a linker like ``type_hierarchy``, which declares scala/rust/swift
      and so must not omit `protocol`.
    """
    full = abstract_type_kind_names()
    offenders: list[str] = []
    for pkg_src in sorted((repo_root / "packages").glob("*/src")):
        if not pkg_src.parent.name.startswith("hypergumbo-core"):
            continue
        for path in sorted(pkg_src.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:  # pragma: no cover - registry source is valid
                continue
            guarded = _language_guarded_line_spans(tree)
            declared = _declared_linker_languages(tree)
            parents: dict[ast.AST, ast.AST] = {
                child: parent
                for parent in ast.walk(tree)
                for child in ast.iter_child_nodes(parent)
            }
            seen: set[int] = set()
            for node in ast.walk(tree):
                names = _string_literal_members(node)
                # ast.walk yields bare ast.AST, which has no lineno in
                # typeshed; every node that yields member literals has one
                # at runtime, so narrow via getattr rather than a cast.
                lineno: int | None = getattr(node, "lineno", None)
                if names is None or lineno is None or lineno in seen:
                    continue
                present = names & full
                if not present or present == full:
                    continue
                if any(lo <= lineno <= hi for lo, hi in guarded):
                    continue
                if _enclosing_collection_covers(node, parents, full):
                    continue
                missing = sorted(
                    k for k in full - present
                    if declared is None
                    or (ABSTRACT_KIND_LANGUAGES.get(k, frozenset()) & declared)
                )
                if not missing:
                    continue
                seen.add(lineno)
                offenders.append(
                    f"{path.relative_to(repo_root)}:{lineno}: "
                    f"{sorted(names)} omits {missing} — call "
                    f"abstract_type_kind_names() or is_abstract_type()",
                )
    return offenders


def find_axis_drift(repo_root: Path) -> list[str]:
    """Scan the repo for hardcoded ``*KIND*`` sets that drift from the registry.

    Wraps the field-agnostic AST walker in
    :mod:`hypergumbo_core.axis_drift` with the parameterization for
    ``Symbol.kind``: scans for module-level set / frozenset assignments
    whose target name contains ``KIND`` and returns a human-readable
    list of drift locations (file:line references plus the offending
    values).

    Per ADR-0027 §"Phase 1": the registry is seeded with every value
    currently emitted by producer code, so on a clean tree this
    function returns an empty list. Adding a NEW hardcoded value at a
    consumer site without first registering it in :data:`SYMBOL_KINDS`
    causes this scan to surface the addition; that's the structural
    enforcement the registry exists to provide.

    Used by the property test in ``tests/test_symbol_kinds.py`` and the
    pre-commit linter at ``scripts/check-symbol-kind-drift``.
    """
    from hypergumbo_core.axis_drift import find_drift
    return find_drift(
        repo_root,
        name_filter="KIND",
        registry_names=all_symbol_kind_names(),
        # ``PROTOCOL_KINDS`` and ``BRIDGE_KINDS`` in ``edge_types.py``
        # are vocabularies for ``Edge.meta['protocol']`` /
        # ``Edge.meta['bridge_kind']`` — not ``Symbol.kind`` sets.
        # ``_NON_CROSSING_TARGET_KINDS`` in ``io_boundary.py`` is the same
        # shape one axis over: the value space of
        # ``Edge.meta['io_target_kind']`` (INV-nular), which describes what
        # a call site's I/O TARGET is, not what a symbol is.
        # All three share the ``KIND`` substring but live on a different
        # axis; exclude them by name.
        excluded_target_names=(
            "PROTOCOL_KINDS", "BRIDGE_KINDS", "_NON_CROSSING_TARGET_KINDS",
            # ``_GO_TYPED_TARGET_KINDS`` (go.py) is the same io_target_kind
            # value space, keyed by a Go TYPE (WI-suhug): a declared
            # ``net.Conn`` writer is a ``net_stream`` target, not a Symbol.kind.
            "_GO_TYPED_TARGET_KINDS",
            # --- dict / tuple constants (collected since WI-jinuj). Each
            # of these is 0/N conformant with this registry, which is the
            # test that separates a name collision from a consumer: a
            # constant that shares the ``KIND`` substring but none of the
            # vocabulary is a different axis.
            #
            # ``_RELATED_ENDPOINT_KINDS`` (commands/routes.py) is the
            # ``meta["framework_role"]`` vocabulary -- these are not
            # Symbol.kinds (ADR-0027 / audit-findings 0013), and
            # ``_count_related_endpoint_kinds`` reads
            # ``meta.framework_role`` first. Same shape as PROTOCOL_KINDS
            # above.
            "_RELATED_ENDPOINT_KINDS",
            # ``_PROVENANCE_KINDS`` (verify_claims.py) enumerates catalogue
            # PROVENANCE categories (io_primitives, taint_sinks, ...).
            "_PROVENANCE_KINDS",
            # ``_ANNOTATION_KINDS`` (tracker) is the TUI annotation-shape
            # vocabulary (arrow, rect).
            "_ANNOTATION_KINDS",
            # ``_READ_TARGET_KIND_BOUNDARY`` (io_boundary.py) is a CROSS-AXIS
            # map: keys are ``Edge.meta['io_target_kind']`` values, values
            # are io-boundary names. Neither side is a Symbol.kind, so both
            # are excluded here -- the io-boundary linter keeps the VALUES
            # side, which is its own axis.
            "_READ_TARGET_KIND_BOUNDARY",
            # ``_WRITE_TARGET_KIND_BOUNDARY`` (io_boundary.py) is the same
            # cross-axis map in the write direction (WI-suhug).
            "_WRITE_TARGET_KIND_BOUNDARY",
            # ``_PHP_CONTAINER_KINDS`` KEYS are tree-sitter NODE types
            # (class_declaration, trait_declaration); its VALUES are real
            # Symbol.kinds and stay checked, which is what the per-side
            # exclusion is for.
            "_PHP_CONTAINER_KINDS:keys",
            # ``_KIND_ARGUMENT_OF_FACTORY`` and ``KNOWN_KIND_SLOT_HOLES``
            # (check_id_construction.py) are the id linter's own tables:
            # factory name -> the position of its ``kind`` parameter, and
            # (file, id word, Symbol.kind) -> why a mismatch stands. The
            # strings a scan reads from them are function names and reasons.
            "_KIND_ARGUMENT_OF_FACTORY", "KNOWN_KIND_SLOT_HOLES",
            # --- DEBT, NOT A COLLISION (INV-lagot). ``scip/index.py``'s
            # ``_KIND_MAP`` IS a Symbol.kind consumer, not a different
            # axis, so this exclusion is a suppression rather than a
            # name-collision exemption. DELETE THIS LINE when INV-lagot
            # closes.
            "_KIND_MAP",
        ),
    )
