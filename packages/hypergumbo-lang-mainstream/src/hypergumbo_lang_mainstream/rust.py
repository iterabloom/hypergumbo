# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rust analysis pass using tree-sitter-rust.

This analyzer uses tree-sitter to parse Rust files and extract:
- Function declarations (fn)
- Struct declarations (struct)
- Enum declarations (enum)
- Impl blocks and their methods
- Trait declarations and their methods, bodyless or default-bodied
  (``method`` symbols named ``Trait::name``)
- Functions declared in ``extern`` blocks (``function`` symbols carrying the
  foreign binding the source states -- ABI, wasm_bindgen ``js_namespace`` /
  ``js_name`` / ``module``, ``#[link]`` / ``#[link_name]`` -- in
  ``meta["ffi_import"]``), so a call to one binds to its declaration instead
  of reaching an I/O catalogue row by short name (INV-lopus). Only a BARE
  call (or the module path it is declared under) reaches one: it has no
  owner, so a method or ``Type::`` call of its name (``SystemTime::now()``)
  is not a call to it, and a name another file ``use``-binds to a path
  outside the crate (``use std::fs::write``) stays that path's
- Named struct fields and enum variants (``field`` symbols)
- Module-level ``const`` items (``const`` symbols) and ``static`` items
  (``variable`` symbols); associated, trait and function-body consts are
  not emitted
- Module-level ``type`` aliases (``type_alias`` symbols; an impl's associated
  ``type`` is not one)
- Function call relationships. Each ``calls`` edge of a call expression
  carries ``callee_token``, the line and byte column of the callee's name
  token, where that token names the callee (``_rust_stamp_callee_token``);
  a call read from a macro body's flat tokens carries none
- ``instantiates`` edges for a construction, onto the struct, or onto the
  enum for a variant: a struct expression (``Point { x, y }``, ``Self { ..
  }``, ``Shape::Circle { r }``; evidence ``ast_new``) and a bound call whose
  callee is a type (the tuple struct ``Wrapper(x)``, the variant
  ``Shape::Square(2)``; evidence ``ast_call``), both with
  ``call_construct="constructor"``. A variant construction also gets a
  ``references`` edge (evidence ``ast_ref``) onto the variant's ``field``
  symbol, so the edges say which variant is built, not only which enum
  (``_rust_variant_reference``). A struct expression's name is read as a
  call's in the same position (``_rust_struct_expression_target``). One that
  does not settle, but whose name or path head the file's import table binds
  to a file of the tree, is reported as an unresolved ``instantiates`` stub
  with the name and qualifier as written, for the shared pass, which owns
  that lookup (ADR-0064) and today reads no construction of a language whose
  modules are files. Any other (a library's type, a glob's) gets no edge. A
  unit struct or unit variant (``Unit``, ``Shape::Empty``) is no
  construction this pass reads
- ``implements`` edges for ``impl Trait for Struct``
- ``meta["runs_with_type"]`` on each method of an ``impl Trait for Type``
  whose trait is shown to be declared outside the tree: the run declares no
  trait of the name (the lookup that decides the ``implements`` edge, over
  every file's declarations; an empty index vouches for nothing), AND the
  header names a standard-library trait not through a ``crate`` / ``self`` /
  ``super`` path, or its path or its name's ``use`` binding starts at a crate
  that is not the tree's (``_rust_trait_is_outside``). A bare name no ``use``
  binds that is no std trait (a glob's, a prelude's) is not marked, nor is
  an impl of a trait a ``macro_rules!`` of the tree declares under a path
  the tree roots. Values: ``destructor`` for ``Drop``, ``operator`` for a ``core::ops`` / ``core::cmp`` trait,
  ``conversion`` for ``From`` / ``Into`` / ``TryFrom`` / ``TryInto`` /
  ``AsRef`` / ``AsMut``, ``trait_impl`` for any other (``Debug``,
  ``Iterator``, ``tower::Service``). The language or code outside the tree
  runs these on values of the type, and no call expression of the tree names
  them. Only a method that takes ``self`` is marked: a trait function with no
  receiver (``Default::default``, ``From::from``, ``FromStr::from_str``)
  builds a value rather than running on one, so it stays a dead-code
  candidate unless something calls it. Read from the impl header, never the
  method's name: an inherent ``fn eq`` is not marked, and an impl of a trait
  of the tree is reached through that trait (``dispatches_to``)
- ``module_attr_ref`` edges for bare path-attribute reads
- Import relationships (use statements). A ``use`` path that starts inside
  the tree (``crate``, ``self``, ``super``, or an in-tree package's name)
  imports the module file it reaches (``_InTreeCrates``); a path into the
  file's own inline modules emits no edge, and any other path imports a
  ``module`` placeholder. The same layout binds a function VALUE named
  through a ``use`` path to the one free function of that name in the file
  it reaches (``_rust_function_in_module``), and gives each file's import
  table its files (a CALL through a ``use`` path is the shared pass's)
- Axum route handlers (.route("/path", get(handler)))
- Actix-web route attributes (#[get("/path")], #[post("/path")]), recorded in
  ``meta["annotations"]`` for the framework YAML patterns to match

If tree-sitter with Rust support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, structs, enums, traits with signatures and annotations;
   extract struct field types for the base-class field type registry
   and function/method return types for a return-type registry. A
   function inherits ``#[cfg(test)]`` from an enclosing test module (so
   the slicer can exclude test helpers) and its impl block's attributes
   (e.g. PyO3 ``#[pymethods]``), which are written once on the impl.
2. Pass 2: Extract call edges, ``implements`` edges, ``async_spawn`` call
   edges for a bare function reference passed to a spawn function, calls
   appearing only inside macro bodies, ``references`` edges
   (``evidence_type="function_reference"``) for a function named as a value
   (``Cmd { run: handler }``, ``let f = handler``, ``xs.iter().map(parse)``;
   ``_is_rust_value_position``), ``module_attr_ref`` edges, use edges, and
   Axum usage contexts, and build each file's import table.
   - The import table (ADR-0064, piece b; ``_rust_import_scope``): every
     module-scope ``use`` and ``mod m;`` binding whose path the crate layout
     (``_InTreeCrates.locate``, the resolver the ``imports`` edges use) turns
     into a FILE of the tree, as an ``ImportScope`` whose modules are files:
     a path ending at a module file is a namespace binding, a path going on
     to an item an explicit binding, ``use ...::*`` of a module file a
     wildcard. Libraries are left out, and so is a ``use`` inside a block:
     it binds its names in that block alone, and the table has one meaning
     per name. The edge pass reads those per block
     (``_rust_scoped_use_aliases``, the innermost block winning); a call
     through one to an item of the tree has no binding in the table and
     stays an unresolved stub. A path a call writes that the
     analyzer followed to a module file, but that the table cannot read by
     its head (``crate::db::f()`` where ``db.rs`` passes ``f`` on, a
     receiver whose type is written ``crate::db::Conn``), is added as a
     namespace binding too (``_follow``), when it reached exactly one file
     and the table has no binding of that name. ``analyze`` returns the
     tables in ``AnalysisResult.import_scopes``; the ``inherited_calls``
     linker reads them.
   - A call is BOUND here only on Rust's own evidence in hand (ADR-0064): an
     item of the caller's own module (a bare ``f()`` or tuple-struct
     ``W(x)``, ``same_module``; INV-lopus), or of a module of this file a
     wildcard opens (``use super::*`` in ``mod tests``, ``import``); the item
     a path names in this file (``Foo::new()`` with ``impl Foo`` here,
     ``qualified``; ``Self::new()``, ``own_type``); a path rooted at
     ``crate`` / ``self`` / ``super`` / an in-tree crate, followed to the
     file that declares the item (``_rust_path_target``, ``qualified``); a
     path that starts at an inline ``mod m { }`` of the module the call is
     written in (``m::f()`` is ``self::m::f()``: the module is in scope by
     its declaration, so no import-table binding exists for the shared pass;
     ``_rust_inline_module_item``, ``qualified``); a
     method of the receiver's known type declared in this file (``self``, a
     ``self`` field chain, a typed local or parameter, a call whose return
     type is known; ``receiver_type`` / ``own_type``); and, for a receiver of
     no type or of a type parameter, the trait's own declaration when every
     method of the name in the tree is that trait's (INV-hupis; ``name``).
   - Every other call is REPORTED (but for the generic trait-method names
     below): an unresolved stub with
     ``qualifier`` (the owner a path call writes, ``db::connect``,
     ``Conn::new``) or ``receiver_type_hint`` (the receiver's type), or no
     fact for a bare name, which the linker looks up in the import table.
     A method call on a receiver none of that types states where the
     receiver came from (``receiver_origin``, ADR-0064 step 1): an inline
     call (``a.b().g()``, a chain link by link, at most
     ``receiver_origin.DEPTH_CAP`` deep) or a local whose ``let`` in force
     at the use (``_rust_binding_in_force``: shadowing read, a pattern of
     the name between them leaving it unknown) binds it to a call, through
     parentheses and ``&`` only. Never through ``?``, ``.await`` or the
     ``.unwrap()`` family: a wrapped value is not typed as what it wraps.
     The producing call is stated as a stub of it would state it
     (``_rust_path_call``, ``_rust_method_receiver``), save its own
     receiver (``_link_receiver``): a call's result, inline or a local bound
     to one, is stated by its own origin, and the analyzer's type only where
     the source writes it (``self``, a parameter, ``let x: T``, a struct
     literal, a field of one of these), never one its return-type registry
     read through ``Result`` / ``Option``; the shared pass
     resolves it and reads its callee's ``meta["return_type"]``, written
     here from the declaration's type node as the source writes it. A
     method or trait function that takes no ``self`` is recorded
     ``meta["static"]`` (``_rust_takes_self``): an associated function,
     called by its path, which the shared pass never binds a method call
     ``v.f()`` to. A name looked up among every declaration of the run, a nearness hint (the
     caller's directory) or this file's one-symbol-per-name table is no
     reason to bind on its own; outside macro bodies the only such lookup is
     the trait check above, which binds on what every holder of the name
     shares.
   - Local types come from a var-type map kept per function
     (``ScopedVarTypes``): parameters, ``let`` annotations, constructor /
     struct-literal initializers, enum-variant destructuring patterns,
     ``let x = recv.method()`` chained through the return-type registry, and
     ``let x = function()`` (also ``function().method()``) through the
     declared return type of the one function the name reaches from this
     file, put in this file's terms when that function is another file's
     and the tree declares two types of the name (the declaring file's
     ``use`` path, or no type when this file means another type of the
     name: ``_rust_return_type_seen_from``, WI-zosik); and ``let x =
     Command::new(..).spawn()?`` through the std library-signature rows
     (``_rust_library_type``, WI-rupah). A binding belongs to the ``fn``
     that makes it, first writer in the function wins (INV-zabud). A
     receiver declared as a smart pointer or guard (``Arc<T>``,
     ``MutexGuard<'_, T>``, ``arc_swap::Guard<T>``) is typed as ``T``
     (``_RUST_DEREF_SEE_THROUGH``, WI-nutot).
   - Generic trait methods (``into``, ``clone``, ``new``, ``parse``, ...;
     the shared ``SUPPRESSED_METHOD_NAMES`` set) emit no stub when the call
     gives the linker nothing to bind on: an untyped receiver, a library's
     receiver type or owner (``s.to_string()`` on a ``&str``,
     ``Vec::new()``, ``String::from(s)``), or a bare name no ``use`` binds
     (``parse()``). A METHOD call withheld so is written as a stub that
     carries ``awaits_backend``: a type backend's index can name its callee
     at that token, and the pipeline removes every such stub none named
     (``merge_producers.drop_stubs_no_backend_named``), so a caller of
     ``analyze_rust`` alone sees these stubs and a map never does. A ``use`` binding or a path written from a crate root, a
     library module the call is attributed to, or an owner or receiver type
     not provably a library's keeps the stub.
   - An unresolved external call still records its owning module on the
     ``ExternalRef``, rebuilt from ``use`` aliases, written type paths, and
     the inferred type of a field or chained receiver, so I/O-primitive
     catalogs can match it; a name the import table binds to a file of the
     tree is not attributed to a module that way.
   - ``impl Trait for T`` with a trait outside the analyzed files yields
     an unresolved ``implements`` edge at confidence 0.70; std traits are
     filtered out, except ``Display``/``From``/``Error``/``Default`` on
     error types.
3. Post-process: Extract decorated_by edges from attribute metadata

Scope in identity. Every stable_id hashes the inline ``mod`` blocks and
functions enclosing the item (``_rust_hash_scope``): callables and members
through ``rust_hashed_qualified_name`` (``a::Inner::go``, not
``Inner::go``), structs, enums and traits through
``overload_arity.scoped_table_stable_id`` (not the backstop's bare-name table
key). Without the scope, two ``struct Inner`` in ``mod a`` and ``mod b`` and
their members would tie, and deleting the first would move the second's ids.
A top-level item has an empty scope, so its id is the unscoped value
(INV-fabih). A non-plain ``impl`` block is in the scope too
(``_rust_impl_label``: its header, lifetimes left out, its own parameters
by position), so ``fmt`` in ``impl Display for Foo`` and in ``impl Debug
for Foo``, or ``f`` in ``impl Foo<A>`` and ``impl Foo<B>``, do not tie (they
did until scheme v15); a plain ``impl Foo`` adds nothing. The ``#[cfg(...)]``
guards of the item and of every enclosing ``mod`` / ``fn`` / ``impl`` /
``trait`` / ``extern`` block are in the scope too (``_rust_cfg_label``, as
written, layout dropped; struct fields and enum variants through
``rust_guarded_name``; module-level ``const`` / ``static`` / ``type``
through ``rust_hashed_qualified_name``), so ``#[cfg(unix)] fn open()`` and
``#[cfg(windows)] fn open()`` do not tie (they did until scheme v17).
Since scheme v19 (WI-sifar) an inner ``#![cfg(...)]`` at the head of such a
block's body is that block's guard, hashed in the outer spelling, and a
``#[cfg_attr(P, cfg(Q))]`` is a guard (``_rust_guard``); a file's own
``#![cfg]`` is not read; the arguments of ``any(...)`` / ``all(...)`` are
sorted, and nothing else in a predicate is rewritten (``_rust_predicate``).

Parity with the SCIP backend
----------------------------
Symbol ids and ``stable_id`` values emitted here must be byte-identical to
those the ``rust-analyzer`` SCIP backend assigns the same item (WI-zakub), or
the two backends would double-count every shared Rust symbol in a cached
analysis. ``hypergumbo_lang_mainstream.rust_scip`` re-uses this module's own
signature helpers to guarantee that rather than reimplementing them. The
analyzer registers as the ``tree-sitter`` backend with an ADR-0057 merge
anchor (last ``::`` segment of the name, item span) so its records pair
with the SCIP backend's.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Rust-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-rust package for grammar
- Two-pass allows cross-file call resolution
- Route detection enables `hypergumbo routes` command for Rust

Population of ``is_exported`` follows Rust's visibility rule: an item is
exported only when its declaration carries an unqualified ``pub`` modifier;
``pub(crate)`` / ``pub(super)`` / private items are not exported. Some
constructs carry no visibility modifier of their own. A bodyless trait
method is always marked exported, even in a private trait. An enum variant
inherits the *enum's* export status (its ``modifiers`` remain the
variant's own). A default-bodied trait method and a method in an
``impl Trait for T`` block go through the ``pub`` test like any function,
so they are never marked exported.

IMPORTED TYPE NAMES (stable-id scheme v17, WI-palus). Every type a typed
stable id hashes is written through the file's ``use`` declarations and the prelude
(``_rust_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import re
from pathlib import Path
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterator, NamedTuple, Optional

from hypergumbo_core.analyzer_disclosure import SUPPRESSED_METHOD_NAMES
from hypergumbo_core.ir import (
    Edge, ExternalRef, Span, Symbol, UsageContext, callee_name_of, make_pass_id,
)
from hypergumbo_core.qualified_name_axis import (
    QUALIFIED_NAME_SEPARATORS,
    separator_for_language,
)
from hypergumbo_core.analyze.base import (
    constructed_from_callee,
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    ancestor_labels,
    emit_module_attribute_refs,
    find_child_by_type,
    iter_tree,
    file_anchor_symbol,
    layout_free,
    make_file_id,
    make_file_stable_id,
    symbol_declared_by,
    symbols_at,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    refused_tie,
    tie_candidates,
    node_text,
    visibility_from_modifiers,
    declares_async,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.overload_arity import scoped_table_stable_id
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    MergeAnchor,
    last_segment,
    register_analyzer,
)
from hypergumbo_core.analyze.var_scope import ScopedVarTypes
from hypergumbo_core.receiver_origin import DEPTH_CAP, call_origin
from hypergumbo_core.symbol_kinds import runs_on_a_value
from hypergumbo_core import resolved_by
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
    extract_preceding_doc_comment,
)

from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.library_signatures import is_community_token, load_library_signatures

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("rust")

# Smart pointers and guards whose ``Deref`` target is their one type argument
# (WI-nutot). A method called on one (``backend: &Guard<Arc<DNSBackend>>``,
# then ``backend.lookup()``) reaches the inner type by auto-deref: Rust looks
# for the method on the wrapper first, and these wrappers declare none to find
# (their API is associated functions, ``Arc::clone(&a)``, ``MutexGuard::map``,
# precisely so they shadow nothing of the target's). So the receiver's type is
# the inner one, and the wrapper is never reported as the method's owner.
# Seen through by bare name, std's and the common crates' alike (parking_lot's
# and tokio's guards, ``arc_swap::Guard``), and only when the written type has
# exactly one type argument: ``dashmap``'s ``Ref<'a, K, V>`` derefs to ``V``,
# not to its first argument, so a wrapper of several type arguments is not
# read through at all. ``Pin`` and ``Cow`` are not here: they declare methods
# of their own (``as_mut``, ``to_mut``).
_RUST_DEREF_SEE_THROUGH: frozenset[str] = frozenset({
    "Box", "Arc", "Rc", "ManuallyDrop",
    "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard",
    "MappedMutexGuard", "MappedRwLockReadGuard", "MappedRwLockWriteGuard",
    "OwnedMutexGuard", "OwnedRwLockReadGuard", "OwnedRwLockWriteGuard",
    "Ref", "RefMut", "Guard",
})

# The wrappers a STRUCT FIELD's type is unwrapped through, for the field-type
# registry (``_unwrap_deref_type``): the deref wrappers above, plus the
# interior-mutability cells and ``Pin`` the registry has always read through
# (e.g. Box<App> → App, Arc<Mutex<Client>> → Client).
_RUST_DEREF_WRAPPERS: frozenset[str] = _RUST_DEREF_SEE_THROUGH | frozenset({
    "Mutex", "RwLock", "RefCell", "Cell", "Pin",
})

# Async spawn functions that schedule a task on an executor.
# When we see e.g. tokio::spawn(my_task), the interesting call target
# is ``my_task``, not ``spawn`` itself.
_SPAWN_FUNCTIONS: frozenset[str] = frozenset({
    "tokio::spawn", "tokio::task::spawn",
    "tokio::task::spawn_blocking",
    "rayon::spawn", "rayon::spawn_fifo",
    "async_std::task::spawn",
    "async_std::task::spawn_blocking",
})

# Axum HTTP method functions that define route handlers
# Used by _extract_axum_usage_contexts for YAML pattern matching
AXUM_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def find_rust_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Rust files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _find_child_by_field(node: "tree_sitter.Node", field_name: str) -> Optional["tree_sitter.Node"]:
    """Find child by field name."""
    return node.child_by_field_name(field_name)


def _rust_written_return_type(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """The return type a ``function_item`` / ``function_signature_item``
    declares, as the source writes it: the ``return_type`` field node's text
    (``&mut SearcherBuilder``, ``Self``, ``crate::a::Foo``, ``Result<Foo,
    E>``), for ``Symbol.meta["return_type"]`` (ADR-0064 step 1, ruling 3:
    every producer writes the type as written; a reader strips what it does
    not want). Read from the type NODE, not from ``Symbol.signature``
    (ADR-0058). ``None`` when no return type is written or it is ``()``: the
    function returns nothing a receiver could be."""
    type_node = _find_child_by_field(node, "return_type")
    if type_node is None or type_node.type == "unit_type":
        return None
    return node_text(type_node, source)


def _extract_rust_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a Rust function_item node.

    Returns a signature string like "(x: i32, y: String) -> bool" or None
    if extraction fails.

    Also accepts ``function_signature_item`` — a trait method with no
    default body (WI-duguk). That node carries the same ``parameters`` /
    ``return_type`` fields as ``function_item`` and differs only in having no
    ``body``, which this extractor never reads. For a trait contract the
    signature is the entire content of the member, so declining to extract it
    would make the emitted symbol strictly less useful than its impl-side
    counterpart.

    Args:
        node: A tree-sitter function_item or function_signature_item node.
        source: Source bytes of the file.
    """
    if node.type not in ("function_item", "function_signature_item"):
        return None  # pragma: no cover

    params_node = _find_child_by_field(node, "parameters")
    if not params_node:
        return None  # pragma: no cover

    # Extract parameters
    param_strs: list[str] = []
    for child in params_node.children:
        if child.type == "parameter":
            # Each parameter has pattern and optional type
            pattern_node = _find_child_by_field(child, "pattern")
            type_node = _find_child_by_field(child, "type")

            if pattern_node and type_node:
                param_name = node_text(pattern_node, source)
                param_type = node_text(type_node, source)
                param_strs.append(f"{param_name}: {param_type}")
            elif pattern_node:  # pragma: no cover
                # No type annotation (rare in Rust)
                param_strs.append(node_text(pattern_node, source))
        elif child.type == "self_parameter":
            # Handle &self, &mut self, self, etc.
            self_text = node_text(child, source)
            param_strs.append(self_text)

    sig = "(" + ", ".join(param_strs) + ")"

    # Extract return type if present
    return_type_node = _find_child_by_field(node, "return_type")
    if return_type_node:
        ret_type = node_text(return_type_node, source)
        # Remove the leading "-> " if tree-sitter includes it
        if ret_type.startswith("-> "):  # pragma: no cover
            ret_type = ret_type[3:]
        sig += f" -> {ret_type}"

    return sig


def normalize_rust_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Rust signature for typed stable_id (spec §6 typed tier).

    The names-first rule, with a method's receiver written in one spelling
    first (:func:`_rust_canonical_receiver`): the shared rule skips ``self``,
    ``&self`` and ``&mut self`` alike (v15 hashed ``fn f(self)``, ``fn
    f(&self)`` and ``fn f(&mut self)`` as one text), and hashed a typed
    receiver (``self: &Self``) by its type, so each receiver is first given
    the spelling its class hashes: ``&self`` (skipped, so a ``&self``
    method's text is unchanged), ``self: &mut Self`` (``&mut Self``),
    ``self: Self`` (``Self``), ``&'a self`` / ``&'a mut self`` as written.
    A ``'`` opens no string in Rust (``&'a str``), so only ``"`` does.

    A parameter is ``pattern: Type``, and the shared rule takes the type
    after its first ``:``; a pattern holding a ``:`` of its own (a struct
    pattern binding a field to another name, ``Point { x: px, y }: Point``;
    a path, ``foo::W(x): foo::W``) is first given the stand-in name ``_``
    (:func:`_rust_pattern_stand_in`), so it hashes its type alone, as a
    named parameter does. Through scheme v20 ``(Point { x: px, y }: Point)``
    hashed ``(px, y }: Point)`` and renaming ``px`` moved the id (WI-dufoj).
    """
    from hypergumbo_core.analyze.base import (
        find_matching_paren,
        normalize_signature_names_first,
        split_params_top_level,
    )
    if signature and signature.startswith("("):
        close = find_matching_paren(signature, 0, quotes='"')
        params = split_params_top_level(signature[1:close], quotes='"') if close > 0 else []
        receiver = _rust_canonical_receiver(params[0]) if params else None
        if receiver is not None:
            params = [receiver, *params[1:]]
        patterns = [_rust_pattern_stand_in(p) for p in params]
        if receiver is not None or patterns != params:
            signature = "(" + ", ".join(patterns) + signature[close:]
    return normalize_signature_names_first(
        signature, type_params, return_sep="->", skip_self=True, quotes='"',
    )


def _rust_type_separator(param: str) -> int:
    """The index of the ``:`` between a parameter's pattern and its type:
    the first outside brackets and strings that is not half of a ``::``, or
    -1 (a receiver ``&self`` has none)."""
    depth = 0
    index = 0
    while index < len(param):
        ch = param[index]
        if ch == '"':
            close = param.find('"', index + 1)
            index = len(param) if close < 0 else close + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            if param.startswith("::", index):
                index += 2
                continue
            return index
        index += 1
    return -1


def _rust_pattern_stand_in(param: str) -> str:
    """``param`` with its pattern written ``_`` when the pattern holds a
    ``:`` the shared names-first rule would cut at (WI-dufoj), else as
    written, so every other parameter's text is unchanged."""
    separator = _rust_type_separator(param)
    if separator > 0 and ":" in param[:separator]:
        return "_" + param[separator:]
    return param


#: A short receiver: ``self``, ``mut self``, ``&self``, ``&'a mut self``.
_RUST_SHORT_RECEIVER_RE = re.compile(
    r"(?P<ref>&\s*(?:'(?P<lifetime>\w+)\s*)?(?P<mut>mut\s+)?)?(?:mut\s+)?self")
#: A typed receiver: ``self: T`` / ``mut self: T``.
_RUST_TYPED_RECEIVER_RE = re.compile(r"(?:mut\s+)?self\s*:\s*(?P<type>.+)", re.DOTALL)
#: A typed receiver's type that is a reference to ``Self``.
_RUST_SELF_REFERENCE_RE = re.compile(r"&\s*(?:'(?P<lifetime>\w+)\s*)?(?P<mut>mut\s+)?Self")


def _rust_canonical_receiver(param: str) -> Optional[str]:
    """The one spelling of a receiver parameter, or ``None`` for any other
    parameter (WI-haras).

    Every spelling of a receiver class is written as the spelling its
    commonest form already hashed, so only the other spellings move:

    - by value (``self``, ``mut self``, ``self: Self``, ``mut self: Self``)
      -> ``self: Self``. ``mut`` on the binding is not part of the signature:
      it lets the body reassign its own copy, and a caller sees the same
      ``fn(Self)`` (v15 hashed ``mut self`` as written);
    - shared reference (``&self``, ``&'_ self``, ``self: &Self``) -> ``&self``,
      which the names-first rule skips: ``'_`` is an elided lifetime, i.e.
      none;
    - mutable reference (``&mut self``, ``&'_ mut self``, ``self: &mut
      Self``) -> ``self: &mut Self``;
    - a NAMED lifetime is kept, since it ties the receiver to other
      parameters or the result: ``&'a self`` and ``self: &'a Self`` ->
      ``&'a self`` (``&'a mut self`` likewise);
    - any other typed receiver (``self: Box<Self>``, ``self: Pin<&mut
      Self>``) -> ``self: <its type>``, so it keeps its type.
    """
    text = param.strip()
    short = _RUST_SHORT_RECEIVER_RE.fullmatch(text)
    if short is not None:
        lifetime, by_ref, mutable = short["lifetime"], short["ref"] is not None, short["mut"] is not None
    else:
        typed = _RUST_TYPED_RECEIVER_RE.fullmatch(text)
        if typed is None:
            return None
        written = " ".join(typed["type"].split())
        if written == "Self":
            return "self: Self"
        reference = _RUST_SELF_REFERENCE_RE.fullmatch(written)
        if reference is None:
            return f"self: {written}"
        lifetime, by_ref, mutable = reference["lifetime"], True, reference["mut"] is not None
    if not by_ref:
        return "self: Self"
    if lifetime is not None and lifetime != "_":
        return f"&'{lifetime} mut self" if mutable else f"&'{lifetime} self"
    return "self: &mut Self" if mutable else "&self"


_RUST_BUILTIN_RETURN_TYPES = frozenset({
    "i8", "i16", "i32", "i64", "i128", "isize",
    "u8", "u16", "u32", "u64", "u128", "usize",
    "f32", "f64", "bool", "char", "str", "String",
    "()", "Self", "self",
})

#: Wrappers that project to their FIRST type argument (``Result<T, E>``,
#: ``Option<T>``), however their path is written (``io::Result<T>``).
_RUST_UNWRAP_WRAPPERS = ("Result", "Option")


def _rust_top_level_args(s: str) -> list[str]:
    """The comma-separated arguments of a generic arg list, respecting nested
    ``<...>`` so ``HashMap<K, V>, E`` yields ``HashMap<K, V>`` and ``E``, not
    ``HashMap<K``.
    """
    args: list[str] = []
    depth = 0
    start = 0
    for i, c in enumerate(s):
        if c == "<":
            depth += 1
        elif c == ">":
            depth -= 1
        elif c == "," and depth == 0:
            args.append(s[start:i].strip())
            start = i + 1
    args.append(s[start:].strip())
    return [a for a in args if a]


def _extract_rust_return_type_name(signature: str | None) -> str | None:
    """Extract the return-type name from a Rust function signature.

    Return-type registry entry point for Rust (WI-titor). Signatures
    follow the form ``(params) -> ReturnType`` produced by
    ``_extract_rust_signature``. The extractor:

    * leaves opaque returns unregistered — ``impl Trait`` and
      ``dyn Trait`` (no concrete name for ``var_types`` to consume);
    * strips references and lifetimes — ``&'a T`` / ``&mut T`` / ``&T`` → ``T``;
    * unwraps ``Result<T,E>`` / ``Option<T>`` (``_RUST_UNWRAP_WRAPPERS``)
      to the first type argument, and a deref wrapper
      (``_RUST_DEREF_SEE_THROUGH``: ``Box<T>``, ``Arc<T>``,
      ``MutexGuard<'_, T>``, ``arc_swap::Guard<T>``, ...) of exactly one
      type argument to that argument, by the wrapper's last path segment
      (``io::Result<T>``, ``std::sync::Arc<T>``) and lifetimes left out,
      recursing so nested wrappers like ``Guard<Arc<Client>>`` reduce to
      ``Client`` (WI-nutot);
    * strips other generics (``Vec<User>`` → ``Vec``, consistent with
      ADR-0006 §Limitations / ``generic_strip_pattern``);
    * strips module paths (``std::sync::Mutex`` → ``Mutex``) because
      symbols are stored under bare names;
    * filters builtins (``i32`` / ``bool`` / ``()`` / ``String`` etc.)
      and non-identifier residues.

    Returns ``None`` when the residue carries no information the
    receiver-type chain can use.
    """
    if not signature:
        return None
    arrow_idx = signature.find("->")
    if arrow_idx < 0:
        return None
    ret_part = signature[arrow_idx + 2:].strip()
    if not ret_part:
        return None  # pragma: no cover - _extract_rust_signature never emits "-> "

    if ret_part.startswith("impl ") or ret_part.startswith("impl<"):
        return None
    if ret_part.startswith("dyn "):
        return None

    while ret_part.startswith("&"):
        ret_part = ret_part[1:].lstrip()
        if ret_part.startswith("'"):
            space_idx = ret_part.find(" ")
            if space_idx < 0:
                return None  # pragma: no cover - lifetime-only return
            ret_part = ret_part[space_idx + 1:].lstrip()
        if ret_part.startswith("mut "):
            ret_part = ret_part[4:].lstrip()
        if not ret_part:
            return None  # pragma: no cover

    angle_idx = ret_part.find("<")
    if angle_idx > 0 and ret_part.endswith(">"):
        wrapper = ret_part[:angle_idx].strip().rsplit("::", 1)[-1]
        args = _rust_top_level_args(ret_part[angle_idx + 1:-1])
        types = [a for a in args if not a.startswith("'")]
        if wrapper in _RUST_UNWRAP_WRAPPERS and types:
            return _extract_rust_return_type_name(f"-> {types[0]}")
        if wrapper in _RUST_DEREF_SEE_THROUGH and len(types) == 1:
            return _extract_rust_return_type_name(f"-> {types[0]}")

    if angle_idx >= 0:
        ret_part = ret_part[:angle_idx]

    if "::" in ret_part:
        ret_part = ret_part.rsplit("::", 1)[-1]

    if not ret_part or ret_part in _RUST_BUILTIN_RETURN_TYPES:
        return None
    if ret_part.replace("_", "").isalnum():
        return ret_part
    return None  # pragma: no cover - non-identifier residue (extractor invariants filter earlier)


def _normalize_rust_type_to_bare_name(type_text: str) -> str | None:
    """Reduce a Rust type expression to a bare type identifier or None.

    Shared helper used by ``_extract_param_types_rust`` and the
    let-binding var_types walker. Mirrors the residue path of
    ``_extract_rust_return_type_name`` (after the arrow-strip and
    wrapper-unwrap steps): strip references and lifetimes, unwrap
    Result/Option and the deref wrappers (``Arc``, ``MutexGuard``, ...),
    strip other generics, strip module paths, filter builtins / opaque
    types / non-identifiers.

    Returns ``None`` when no useful concrete name remains — fail-open per
    ADR-0006's "extra edges are preferable to missing edges, but never
    forge a name we can't justify" posture.
    """
    return _extract_rust_return_type_name(f"-> {type_text.strip()}")


def _extract_param_types_rust(
    node: "tree_sitter.Node", source: bytes
) -> dict[str, str]:
    """Extract parameter ``name -> type`` mapping from a Rust function_item.

    The result seeds the function's ``var_types`` bindings so method calls
    on typed parameters (``fn process(client: Client) { client.send() }``)
    resolve to ``Client::send`` instead of falling through to the
    short-name ambiguity guard (WI-titor).

    Skips ``self`` / ``&self`` / ``&mut self`` (they're handled
    separately by ``_get_impl_target`` + ``field_type_registry``).
    Type-normalization (reference strip, lifetime strip, generic strip,
    builtin filter) goes through ``_normalize_rust_type_to_bare_name``
    so the same rules apply at param sites and at return sites.
    """
    if node.type != "function_item":
        return {}  # pragma: no cover - caller invariant
    params_node = _find_child_by_field(node, "parameters")
    if not params_node:
        return {}  # pragma: no cover - well-formed function_item always has parameters
    out: dict[str, str] = {}
    for child in params_node.children:
        if child.type != "parameter":
            continue
        pattern_node = _find_child_by_field(child, "pattern")
        type_node = _find_child_by_field(child, "type")
        if not pattern_node or not type_node:
            continue  # pragma: no cover - self_parameter has no pattern; pattern-only params (no annotation) are rare in Rust
        param_name = node_text(pattern_node, source)
        param_type = node_text(type_node, source)
        bare = _normalize_rust_type_to_bare_name(param_type)
        if param_name and bare:
            out[param_name] = bare
    return out


def _extract_enum_variant_field_types_rust(
    root_node: "tree_sitter.Node", source: bytes
) -> dict[str, list[str | None]]:
    """Map ``EnumName::Variant`` -> positional tuple-field types.

    Feeds match-arm / ``if let`` / ``while let`` / destructuring-``let`` binding
    inference: a local destructured from a tuple-struct enum variant
    (``Cmd::Query(q)``) adopts the variant's field type, so a later
    ``q.method()`` resolves to the concrete impl instead of collapsing to a
    short-name-ambiguous method, which would leave every concrete handler of
    a subcommand-dispatch enum with no incoming calls (WI-kodap). A position
    whose type is a builtin
    / opaque / non-identifier normalizes to ``None`` (skipped at bind time, but
    the slot is kept so multi-field patterns stay positionally aligned). Unit
    and struct-like (``Named { x: Foo }``) variants are not indexed — their
    bindings are field-named, not positional.
    """
    result: dict[str, list[str | None]] = {}
    for node in iter_tree(root_node):
        if node.type != "enum_item":
            continue
        enum_name_node = _find_child_by_field(node, "name")
        if enum_name_node is None:  # pragma: no cover - grammar invariant
            continue
        enum_name = node_text(enum_name_node, source)
        for variant in iter_tree(node):
            if variant.type != "enum_variant":
                continue
            v_name_node = find_child_by_type(variant, "identifier")
            ofdl = find_child_by_type(variant, "ordered_field_declaration_list")
            if v_name_node is None or ofdl is None:
                continue  # unit variant or struct-like variant
            field_types = [
                _normalize_rust_type_to_bare_name(node_text(c, source))
                for c in ofdl.children
                if c.is_named and c.type != "visibility_modifier"
            ]
            if field_types:
                variant_name = node_text(v_name_node, source)
                result[f"{enum_name}::{variant_name}"] = field_types
    return result


def _extract_var_types_rust(
    root_node: "tree_sitter.Node",
    source: bytes,
    method_return_type_registry: dict[str, str] | None,
    free_fn_return_type: "Callable[[str], str | None] | None" = None,
) -> ScopedVarTypes:
    """Build the ``var_name -> type_name`` bindings of a Rust file, per function.

    Seeds ``var_types`` and consumes the return-type registry for
    chained calls (WI-titor).

    SCOPE (INV-zabud). A binding belongs to the ``fn`` that makes it: a
    parameter, a ``let``, a pattern local. Ask the result for the bindings a
    call sees with ``var_types.at(call_node)``. The map was once one per file,
    first writer wins, described as "extra edges, never missing edges"; what
    it gave was a WRONG edge in place of the right one, because the first
    ``db`` in the file typed every later ``db``, including one constructed on
    the line above its call.

    Sources, in tree walk order (the first writer IN THE FUNCTION wins,
    mirrors Go's single-assignment posture):

    1. Function parameters from every ``function_item`` (delegated to
       ``_extract_param_types_rust``).
    2. ``let x: Type = ...`` — explicit type annotation, the strongest
       signal.
    3. ``let x = Type::new(...)`` / ``let x = Type::associated_fn(...)``
       — when the callee is a ``scoped_identifier`` whose path resolves
       to a single bare type, ``x`` adopts that type. This is the
       constructor / associated-function convention and matches Go's
       ``s := Server{}`` rule.
    4. ``let x = Type { ... }`` — ``struct_expression`` body, the type
       is the ``name`` field.
    5. ``let x = receiver.method(...)`` — when ``receiver`` is already
       bound in ``var_types`` and the registry knows
       ``ReceiverType::method``'s return type, ``x`` adopts that return
       type. Without the registry, this returns no binding (fail-open).
    6. ``let x = function(...)`` — the declared return type of the one
       function the name reaches from this file (``free_fn_return_type``;
       see ``_infer_type_from_rust_rhs``).

    Returns an empty map when no patterns match; never raises.
    """
    var_types = ScopedVarTypes(remember=True)
    registry = method_return_type_registry or {}
    enum_variant_field_types = _extract_enum_variant_field_types_rust(
        root_node, source
    )

    for node in iter_tree(root_node):
        var_types.close_scopes_before(node)
        if node.type == "function_item":
            var_types.open_scope(node)
            for k, v in _extract_param_types_rust(node, source).items():
                var_types[k] = v
        elif node.type == "tuple_struct_pattern":
            # A tuple-struct enum-variant pattern (match arm, if/while let, or
            # destructuring let) binds each positional local to the variant's
            # field type, so a later `local.method()` resolves to the concrete
            # impl (WI-kodap). The first writer in the function wins.
            type_node = _find_child_by_field(node, "type")
            if type_node is None:  # pragma: no cover - grammar invariant
                continue
            field_types = enum_variant_field_types.get(
                node_text(type_node, source)
            )
            if not field_types:
                continue
            # NB: compare by stable node id — child_by_field_name returns a
            # distinct Python wrapper than the same node in ``node.children``,
            # so an ``is`` check would fail to exclude the variant-path node.
            sub_patterns = [
                c
                for c in node.children
                if c.id != type_node.id and c.type not in ("(", ")", ",")
            ]
            for sub, field_type in zip(sub_patterns, field_types, strict=False):
                if (
                    field_type is not None and sub.type == "identifier"
                    and not var_types.bound_here(node_text(sub, source))
                ):
                    var_types[node_text(sub, source)] = field_type
        elif node.type == "let_declaration":
            pattern_node = _find_child_by_field(node, "pattern")
            if pattern_node is None or pattern_node.type != "identifier":
                continue
            var_name = node_text(pattern_node, source)
            if var_types.bound_here(var_name):
                continue  # the first writer in this function wins
            type_node = _find_child_by_field(node, "type")
            if type_node is not None:
                bare = _normalize_rust_type_to_bare_name(
                    node_text(type_node, source)
                )
                if bare:
                    var_types[var_name] = bare
                    continue
            value_node = _find_child_by_field(node, "value")
            if value_node is None:
                continue
            inferred = _infer_type_from_rust_rhs(
                value_node, source, var_types, registry, free_fn_return_type,
            )
            if inferred:
                var_types[var_name] = inferred
    return var_types


#: The primitive types, which are written lower-case and have associated
#: functions of their own (``u32::from_str_radix``, ``str::from_utf8``).
_RUST_PRIMITIVE_TYPES = frozenset({
    "bool", "char", "str", "u8", "u16", "u32", "u64", "u128", "usize",
    "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64",
})


def _rust_path_names_a_type(path_text: str) -> bool:
    """Whether the path of a call ``<path>::f()`` names a TYPE, so that
    ``f`` is an associated function and may return that type.

    ``File::create(p)`` and ``fs::read_to_string(p)`` are one syntax. The
    first is a function of the type ``File``; the second a function of the
    MODULE ``fs``, and what it returns the syntax does not say. The language
    tells the two apart by naming rule alone: a type is ``UpperCamelCase``,
    a module ``snake_case``. So the path names a type when its last segment
    (generic arguments set aside) starts upper-case, is a primitive, or is
    ``Self``; ``fs``, ``std::fs``, ``crate::flags::config``, ``self`` and
    ``super::util`` do not.

    A type named against the rule (``libc::c_int``) is read as a module and
    its associated call types nothing: the safe direction, because a local
    with no type states no module, where a local typed as a module states a
    wrong one.
    """
    text = path_text.strip()
    # ``Vec::<u8>`` and ``HashMap<String, u8>``: the arguments are no segment.
    text = text.split("<", 1)[0].rstrip(":").strip()
    last = text.rsplit("::", 1)[-1]
    return bool(last) and (last[0].isupper() or last in _RUST_PRIMITIVE_TYPES)


def _qualified_rust_type_path(type_text: str, bare: str) -> str | None:
    """Return the WRITTEN module path of a type expression, or None.

    ``_normalize_rust_type_to_bare_name`` reduces a type expression to its
    terminal identifier — "strip module paths", per its own docstring — which
    is exactly right for the first-party symbol lookups the typed-receiver
    strategies perform, and exactly wrong for the module slot of an edge
    whose receiver type is EXTERNAL. When the source spells ``std::fs::File``
    the path is present in the text, and normalization discards it
    (INV-linub L3).

    This recovers that path WITHOUT re-deriving the type. It is deliberately
    incapable of inventing one: it returns a value only when the written text
    already carries ``::``, and only when the path's terminal segment is the
    ``bare`` name the normalizer produced. That equality check is what binds
    this second reading of the type to the first (LIVE.md's one-fact-two-homes
    rule) — a generic wrapper, an alias, or any shape where the two disagree
    yields None rather than a plausible-looking mismatch.
    """
    text = type_text.strip()
    for prefix in ("&mut ", "&mut", "&"):
        while text.startswith(prefix):
            text = text[len(prefix):].strip()
    while text.startswith("'"):  # lifetime, e.g. `'a str`
        _, _, text = text.partition(" ")
        text = text.strip()
    if text.startswith("mut "):
        text = text[4:].strip()
    text = text.split("<", 1)[0].strip()
    if "::" not in text:
        return None
    if text.rsplit("::", 1)[-1] != bare:
        return None
    return text


def _extract_qualified_var_type_paths(
    root_node: "tree_sitter.Node", source: bytes,
    use_aliases: "dict[str, str] | None" = None,
) -> ScopedVarTypes:
    """``var_name -> WRITTEN qualified type path``, per function (INV-linub L3).

    A companion to ``_extract_var_types_rust``, not a replacement: that map
    holds BARE names because the typed-receiver strategies look them up in the
    first-party symbol tables, and widening it would change resolution. This
    one is consulted only on the unresolved-external path, where a bare name is
    useless and the module slot would otherwise stay ``external``.

    Covers the three shapes where the source writes the path itself:

      1. ``fn dump(f: &mut std::fs::File)``      — parameter annotation
      2. ``let f: std::fs::File = ...``           — binding annotation
      3. ``let s = std::time::Instant::now();``   — scoped construction

    and one where the source writes only the producer: 4. ``let child =
    Command::new(..).spawn().unwrap();`` -- a library call the
    library-signature rows type, through the file's ``use_aliases``
    (``_rust_library_type``, WI-rupah).

    Shapes this does NOT cover — a struct-field receiver and a chained
    receiver — lose the type further upstream, in the receiver walk rather
    than in normalization; the field- and chained-receiver arms of the
    unresolved-external path in ``_extract_edges_from_file`` recover those.

    Scoped to the function and first-writer-wins inside it, exactly as
    ``_extract_var_types_rust`` is (INV-zabud), so the two maps never disagree
    about which binding a name refers to.
    """
    paths = ScopedVarTypes(remember=True)

    def _record(name: str, type_text: str) -> None:
        if paths.bound_here(name):
            return  # first writer in the function, as in _extract_var_types_rust
        bare = _normalize_rust_type_to_bare_name(type_text)
        if not bare:
            return
        qualified = _qualified_rust_type_path(type_text, bare)
        if qualified:
            paths[name] = qualified

    for node in iter_tree(root_node):
        paths.close_scopes_before(node)
        if node.type == "function_item":
            paths.open_scope(node)
            params_node = _find_child_by_field(node, "parameters")
            if params_node is None:  # pragma: no cover - grammar invariant
                continue
            for child in params_node.children:
                if child.type != "parameter":
                    continue
                pattern_node = _find_child_by_field(child, "pattern")
                type_node = _find_child_by_field(child, "type")
                if (  # pragma: no cover - a `parameter` always has both fields
                    pattern_node is None or type_node is None
                ):
                    continue
                if pattern_node.type != "identifier":
                    # A tuple destructure or `_` binds no name to key on.
                    continue
                _record(
                    node_text(pattern_node, source),
                    node_text(type_node, source),
                )
        elif node.type == "let_declaration":
            pattern_node = _find_child_by_field(node, "pattern")
            if pattern_node is None or pattern_node.type != "identifier":
                continue
            var_name = node_text(pattern_node, source)
            type_node = _find_child_by_field(node, "type")
            if type_node is not None:
                _record(var_name, node_text(type_node, source))
                continue
            value_node = _find_child_by_field(node, "value")
            if value_node is None:
                continue
            # Shape 3: `Type::assoc_fn()` where Type is written in full. The
            # constructing call already names the path, so the binding's type
            # is known with no annotation and no `use`. Mirrors the
            # scoped_identifier branch of ``_infer_type_from_rust_rhs`` so the
            # two agree about which node carries the type.
            func_node = (
                _find_child_by_field(value_node, "function")
                if value_node.type == "call_expression" else None
            )
            if func_node is not None and func_node.type == "scoped_identifier":
                path_node = _find_child_by_field(func_node, "path")
                if path_node is None:  # pragma: no cover - grammar invariant
                    continue
                # Only when the path names a type: ``std::fs::read_to_string(p)``
                # is a function of the module ``std::fs`` and constructs no
                # ``fs`` (``_rust_path_names_a_type``).
                if _rust_path_names_a_type(node_text(path_node, source)):
                    _record(var_name, node_text(path_node, source))
            # Shape 4: a library producer's result (WI-rupah). A CALL only:
            # ``let b = a;`` copies no type here, so a path shape 3 read off a
            # free function's module (``crate::flags::config::args()``) is not
            # passed on as if it were a type.
            if (
                not paths.bound_here(var_name)
                and _rust_strip_projections(value_node, source).type == "call_expression"
            ):
                library = _rust_library_type(
                    value_node, source, _aliases_at(use_aliases or {}, node), paths,
                )
                if library:
                    paths[var_name] = library
    return paths


#: Methods that project ``Result<T, E>`` / ``Option<T>`` to ``T``. A receiver
#: reached through one of these IS the inner type, so the type walk steps
#: through them rather than looking them up (WI-papar). Kept to the spellings that
#: unambiguously yield ``T`` -- ``ok()`` yields ``Option<T>`` and is NOT here.
_RUST_RESULT_PROJECTORS = frozenset({
    "unwrap", "expect", "unwrap_or", "unwrap_or_else", "unwrap_or_default",
})


def _rust_strip_projections(
    value_node: "tree_sitter.Node", source: bytes,
) -> "tree_sitter.Node":
    """The expression a ``?``, a ``.unwrap()``-family call or parentheses
    project (``_RUST_RESULT_PROJECTORS``): ``File::create(p)?`` and
    ``File::create(p).unwrap()`` are both ``File::create(p)``, as far as which
    type the value is goes (WI-papar). At most six layers are stepped through."""
    for _ in range(6):
        if value_node.type == "parenthesized_expression" or value_node.type == "try_expression":
            inner = next((c for c in value_node.children if c.is_named), None)
            if inner is None:
                return value_node  # pragma: no cover - a try/paren always wraps an expression
            value_node = inner
            continue
        if value_node.type == "call_expression":
            _fn = _find_child_by_field(value_node, "function")
            if (
                _fn is not None
                and _fn.type == "field_expression"
                and (_fld := _find_child_by_field(_fn, "field")) is not None
                and node_text(_fld, source) in _RUST_RESULT_PROJECTORS
                and (_recv := _find_child_by_field(_fn, "value")) is not None
            ):
                value_node = _recv
                continue
        break
    return value_node


def _rust_full_type_path(path: str, use_aliases: dict[str, str]) -> str | None:
    """The full path a type written ``path`` in this file names, on the
    file's own evidence: a head a ``use`` binds (``Command`` after ``use
    std::process::Command;``, ``process::Command`` after ``use
    std::process;``), or a path rooted at ``std`` / ``core`` / ``alloc``.
    ``None`` for anything else: a bare name no ``use`` binds may be the
    repository's own type."""
    head, _, tail = path.lstrip(":").partition("::")
    if head in use_aliases:
        return f"{use_aliases[head]}::{tail}" if tail else use_aliases[head]
    if head in _RUST_ABSOLUTE_PATH_ROOTS and tail:
        return path.lstrip(":")
    return None


def _rust_library_type(
    node: "tree_sitter.Node",
    source: bytes,
    use_aliases: dict[str, str],
    var_type_paths: dict[str, str],
) -> str | None:
    """The full path of the library type an expression yields, read from the
    library-signature rows (``library_signatures/rust.yaml``, WI-rupah).

    The rows are keyed by the receiver's FULL path and the method or
    associated function (``std::process::Command::spawn`` ->
    ``std::process::Child``), so a call is typed only when its owner is known
    to be the library's: an associated call whose type the file's ``use``
    names (``_rust_full_type_path``), a method on a local already typed this
    way (``var_type_paths``), or a method on such a call, followed down a
    builder chain (``Command::new(..).stdout(..).spawn()``). ``?`` and the
    ``.unwrap()`` family are stepped through. ``None`` when any link is not a
    row: a repository's own ``Command`` matches nothing.
    """
    node = _rust_strip_projections(node, source)
    if node.type == "identifier":
        return var_type_paths.get(node_text(node, source))
    if node.type != "call_expression":
        return None
    func = _find_child_by_field(node, "function")
    if func is None:
        return None  # pragma: no cover - call_expression always has a function field
    rows = load_library_signatures("rust")
    if func.type == "scoped_identifier":
        path_node = _find_child_by_field(func, "path")
        name_node = _find_child_by_field(func, "name")
        if path_node is None or name_node is None:
            return None  # pragma: no cover - `crate::f` / `<T>::f` forms
        owner = _rust_full_type_path(node_text(path_node, source), use_aliases)
        return rows.get(f"{owner}::{node_text(name_node, source)}") if owner else None
    if func.type == "field_expression":
        recv = _find_child_by_field(func, "value")
        field = _find_child_by_field(func, "field")
        if recv is None or field is None:
            return None  # pragma: no cover - field_expression always has both fields
        owner = _rust_library_type(recv, source, use_aliases, var_type_paths)
        return rows.get(f"{owner}::{node_text(field, source)}") if owner else None
    return None


def _infer_type_from_rust_rhs(
    value_node: "tree_sitter.Node",
    source: bytes,
    var_types: dict[str, str],
    method_return_type_registry: dict[str, str],
    free_fn_return_type: "Callable[[str], str | None] | None" = None,
) -> str | None:
    """Try to infer the type a Rust let-binding RHS would yield.

    Mirrors the union of constructor / struct-expression / chained-call
    rules in ``_extract_var_types_rust``. Returns the bare type name or
    ``None`` (fail-open). Pulled out as a helper so the same logic can
    be reused at edge-extraction time if needed.

    ``free_fn_return_type`` answers for a plain function call
    (``get_db()``): the declared return type of the ONE function the name
    reaches from this file, or ``None`` (``_rust_free_fn_return_types``).
    It is a callable and not the registry because the registry is keyed by
    bare name across the whole tree, first writer wins, and two modules may
    each declare a ``get_db`` (INV-hupis).
    """
    # Strip the wrappers that project `Result<T, E>` / `Option<T>` to `T`,
    # because none of them changes WHICH type the receiver is (WI-papar).
    #
    #     File::create(p)?             try_expression
    #     File::create(p).unwrap()     a method call on the Result
    #
    # Both are the same mechanism, and the method-call form is the more common
    # one, so the helper takes both -- and it takes them HERE, in the shared
    # helper, because the shape-3 walker in
    # ``_extract_qualified_var_type_paths`` mirrors this function and the two
    # must not disagree about which node carries the type.
    value_node = _rust_strip_projections(value_node, source)
    if value_node.type == "struct_expression":
        name_node = _find_child_by_field(value_node, "name")
        if name_node is not None:
            return _normalize_rust_type_to_bare_name(
                node_text(name_node, source)
            )
        return None  # pragma: no cover - struct_expression always has a name field
    if value_node.type == "call_expression":
        func_node = _find_child_by_field(value_node, "function")
        if func_node is None:
            return None  # pragma: no cover - call_expression always has a function field
        if func_node.type == "identifier":
            if free_fn_return_type is None:
                return None
            return free_fn_return_type(node_text(func_node, source))
        if func_node.type == "scoped_identifier":
            path_node = _find_child_by_field(func_node, "path")
            if path_node is not None:
                # ``Type::assoc()`` is taken to return ``Type``. A function
                # of a MODULE (``fs::read_to_string``) returns what the
                # syntax does not say (``_rust_path_names_a_type``).
                if not _rust_path_names_a_type(node_text(path_node, source)):
                    return None
                return _normalize_rust_type_to_bare_name(
                    node_text(path_node, source)
                )
            return None  # pragma: no cover - scoped_identifier always has a path
        if func_node.type == "field_expression":
            value_recv = _find_child_by_field(func_node, "value")
            field_recv = _find_child_by_field(func_node, "field")
            if value_recv is None or field_recv is None:
                return None  # pragma: no cover - field_expression always has both fields
            recv_name = node_text(value_recv, source)
            method_name = node_text(field_recv, source)
            recv_type = var_types.get(recv_name)
            if recv_type:
                # The registry is keyed by bare type name.
                key = f"{recv_type.rsplit('::', 1)[-1]}::{method_name}"
                return method_return_type_registry.get(key)
    return None


def _extract_base_type_name(type_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract the base type identifier from a type node.

    Rust type nodes can be complex:
    - type_identifier: simple type like "User" -> return "User"
    - generic_type: "Writer<'a, M, W>" -> extract base type "Writer"
    - reference_type: "&'a M" -> recursively extract inner type "M"
    - scoped_type_identifier: "std::vec::Vec" -> return full path

    Args:
        type_node: A tree-sitter type node.
        source: Source bytes for extracting text.

    Returns:
        The base type identifier string.
    """
    if type_node.type == "type_identifier":
        # Simple type like User
        return node_text(type_node, source)

    if type_node.type == "generic_type":
        # Generic type like Writer<'a, M, W>
        # The 'type' field contains the base type identifier
        base_type = _find_child_by_field(type_node, "type")
        if base_type:
            return _extract_base_type_name(base_type, source)
        # Fallback: return full text
        return node_text(type_node, source)  # pragma: no cover

    if type_node.type == "reference_type":
        # Reference type like &'a M
        # The 'type' field contains the inner type
        inner_type = _find_child_by_field(type_node, "type")
        if inner_type:
            return _extract_base_type_name(inner_type, source)
        # Fallback: return full text
        return node_text(type_node, source)  # pragma: no cover

    if type_node.type == "scoped_type_identifier":
        # Qualified type like std::vec::Vec - keep full path
        return node_text(type_node, source)

    # Other type nodes - return as-is
    return node_text(type_node, source)


def _get_rust_mod_path(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Walk up the tree to find the enclosing ``mod`` chain (within a single file).

    Returns the module names from outermost to innermost, excluding the
    current node. The crate-level module (``lib.rs`` / ``main.rs``) is
    not represented in the tree-sitter AST — only inline ``mod foo { ... }``
    blocks contribute segments.
    """
    mods: list[str] = []
    current = node.parent
    while current is not None:
        if current.type == "mod_item":
            name_node = _find_child_by_field(current, "name")
            if name_node:
                mods.append(node_text(name_node, source))
        current = current.parent
    return list(reversed(mods))


def _rust_hash_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The inline ``mod`` blocks and functions enclosing ``node``, outermost
    first: what a Rust stable_id hashes beside the owner and name (INV-fabih).

    Hashing only ``Owner::name`` for members and the backstop's bare-name
    table key for types would make two ``struct Inner`` (and their ``impl``)
    in ``mod a`` and ``mod b`` -- or two ``fn run`` in them, or two helpers
    nested in two functions -- tie, and deleting the first would move the
    second's id. The crate-level module is the file itself, which the file
    anchor identifies, so a top-level item's scope is empty. ``rust_scip``
    hashes the same chain (WI-zakub parity).

    A non-plain ``impl`` block is a label too (:func:`_rust_impl_label`):
    one type may have several impl blocks that each define the same member,
    told apart only by the block's header (WI-lonoh).

    Since scheme v17 the ``#[cfg(...)]`` guards are in the chain
    (:func:`_rust_cfg_label`, WI-kosug): an enclosing item's guards lead its
    label (``#[cfg(unix)] imp``; an unlabelled item -- a plain ``impl``, a
    ``trait``, an ``extern`` block -- labels by its guards alone), and
    ``node``'s own guards end the chain. ``#[cfg(unix)] fn
    open()`` and ``#[cfg(windows)] fn open()``, or a member of two ``impl
    Foo`` blocks under ``feature = "std"`` and its negation, tied until then
    (split only by occurrence order). An unguarded item's chain is what it
    was.
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        base: Optional[str] = None
        if n.type == "impl_item":
            base = _rust_impl_label(n, source)
        elif n.type in ("mod_item", "function_item"):
            name_node = _find_child_by_field(n, "name")
            base = node_text(name_node, source) if name_node is not None else None
        guard = _rust_cfg_label(n, source) if n.type in _RUST_GUARDED_ITEMS else None
        if guard is None:
            return base
        return guard if base is None else f"{guard} {base}"
    own = _rust_cfg_label(node, source)
    labels = ancestor_labels(node, label)
    return [*labels, own] if own is not None else labels


#: Items whose ``#[cfg]`` guards reach the symbols declared inside them
#: (:func:`_rust_hash_scope`). A struct's or an enum's guards reach its fields
#: and variants through the type's own chain (``type_scope``), which ends in
#: them, so those items need no entry.
_RUST_GUARDED_ITEMS = frozenset({
    "mod_item", "function_item", "impl_item", "trait_item", "foreign_mod_item",
})

def _rust_cfg_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The ``cfg`` guards written on ``node`` (:func:`_rust_guard`), sorted and
    joined by one space; ``None`` when it has none (WI-kosug).

    Read from its outer attributes (``#[cfg(...)]`` before it) and, for an
    item with a body (a ``mod``, ``fn``, ``impl``, ``trait`` or ``extern``
    block), the inner ones at the head of the body (``mod m { #![cfg(unix)]
    ... }``), which guard the item as the outer form does and are hashed in
    its spelling, so moving a guard from one form to the other moves no id
    (WI-sifar). A file's own ``#![cfg]`` (the crate root's, or a module
    file's) is not read: the file anchor identifies the file, every symbol
    of it would move with no tie resolved, and the ``#[cfg] mod x;`` that
    guards a module file from its parent is not read either.

    The predicate is hashed as written, not evaluated, but for the order of
    the arguments of ``any`` / ``all`` (:func:`_rust_predicate`): editing a
    guard moves the id of what it guards.
    """
    items = [*_preceding_attribute_items(node), *_rust_inner_attribute_items(node)]
    guards = sorted(guard for item in items if (guard := _rust_guard(item, source)) is not None)
    return " ".join(guards) if guards else None


def _rust_inner_attribute_items(node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The inner attributes (``#![...]``) at the head of ``node``'s body, when
    ``node`` is an item whose body may hold them (:data:`_RUST_GUARDED_ITEMS`)."""
    body = node.child_by_field_name("body") if node.type in _RUST_GUARDED_ITEMS else None
    return [c for c in body.children if c.type == "inner_attribute_item"] if body is not None else []


def _rust_guard(item: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The guard an attribute item writes, in canonical spacing (``layout_free``,
    with ``separators``: the trailing comma rustfmt writes when it splits a
    predicate over lines is layout, WI-sidus), always in the outer spelling
    ``#[...]``; ``None`` for an attribute that guards nothing.

    ``#[cfg(P)]`` is a guard. So is ``#[cfg_attr(P, ..., cfg(Q), ...)]``
    (WI-sifar): when ``P`` holds it applies ``cfg(Q)``, so the item exists
    unless ``P`` holds and ``Q`` does not. It is hashed as
    ``#[cfg_attr(P, cfg(Q))]``, the attributes it lists that decide nothing
    about existence (``derive(Debug)``, ``doc(cfg(...))``) left out, a
    nested ``cfg_attr`` read the same way; one with no ``cfg`` in it
    (``cfg_attr(feature = "serde", derive(Serialize))``) gates an attribute,
    not the item, and is not a guard.
    """
    attribute = next((c for c in item.named_children if c.type == "attribute"), None)
    if attribute is None or attribute.named_child_count < 2:
        return None
    name, arguments = attribute.named_children[0], attribute.child_by_field_name("arguments")
    if name.type != "identifier" or arguments is None or arguments.type != "token_tree":
        return None
    text = _rust_cfg_text(node_text(name, source), arguments, source)
    return layout_free(f"#[{text}]", separators=True) if text is not None else None


def _rust_cfg_text(word: str, arguments: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``cfg(<predicate>)``, or ``cfg_attr(<predicate>, <the cfg / cfg_attr
    guards it lists>)`` when it lists one (:func:`_rust_guard`); ``None``
    otherwise."""
    segments = _rust_token_segments(arguments)
    if word == "cfg":
        return f"cfg({', '.join(_rust_predicate(s, source) for s in segments)})"
    if word != "cfg_attr" or not segments:
        return None
    kept = [
        text for s in segments[1:]
        if len(s) == 2 and s[0].type == "identifier" and s[1].type == "token_tree"
        and (text := _rust_cfg_text(node_text(s[0], source), s[1], source)) is not None
    ]
    if not kept:
        return None
    return f"cfg_attr({_rust_predicate(segments[0], source)}, {', '.join(kept)})"


def _rust_token_segments(tree: "tree_sitter.Node") -> list[list["tree_sitter.Node"]]:
    """The comma-separated parts of a ``token_tree`` (``(a, b = "x", c(d))``),
    its brackets, its commas and its comments left out; an empty part (after a
    trailing comma) is dropped."""
    segments: list[list["tree_sitter.Node"]] = [[]]
    for child in tree.children[1:-1]:
        if child.type == ",":
            segments.append([])
        elif child.type not in ("line_comment", "block_comment"):
            segments[-1].append(child)
    return [s for s in segments if s]


def _rust_predicate(segment: list["tree_sitter.Node"], source: bytes) -> str:
    """A ``cfg`` predicate (one part of a token tree) as text: a call-shaped
    predicate (``any(...)``, ``all(...)``, ``not(...)``) rebuilt from its
    arguments, each read the same way; any other (``unix``, ``feature =
    "x"``) as written.

    The arguments of ``any`` and ``all`` are sorted (by their canonical
    spacing), so ``any(a, b)`` and ``any(b, a)`` hash alike (owner ruling
    2026-11-23, WI-sifar); nothing more is done: no evaluation, no
    simplification, no de-duplication (``any(a, a)`` stays), no rewriting of
    ``not``. An argument list already in order is rebuilt as it was, so its
    guard hashes as before.
    """
    if len(segment) == 2 and segment[0].type == "identifier" and segment[1].type == "token_tree":
        name = node_text(segment[0], source)
        arguments = [_rust_predicate(s, source) for s in _rust_token_segments(segment[1])]
        if name in ("any", "all"):
            arguments.sort(key=lambda argument: layout_free(argument, separators=True))
        return f"{name}({', '.join(arguments)})"
    return source[segment[0].start_byte:segment[-1].end_byte].decode("utf-8", "replace")


def rust_guarded_name(node: "tree_sitter.Node", source: bytes, scope: list[str], name: str) -> str:
    """``scope::<node's own guards>::name``: the hashed qualified name of a
    member read off its container's ``scope`` (a struct field, an enum
    variant), its own ``#[cfg]`` guards (:func:`_rust_cfg_label`) before its
    name. Without guards it is ``scope::name``, as before scheme v17."""
    own = _rust_cfg_label(node, source)
    return "::".join((*scope, *((own,) if own is not None else ()), name))


#: Nodes a hashed impl header leaves out: lifetimes (Rust's coherence rules
#: ignore them, so two impls that differ only in lifetimes overlap and cannot
#: both define a member) and comments.
_RUST_HEADER_DROPPED = frozenset({
    "lifetime", "lifetime_parameter", "line_comment", "block_comment",
})
#: List-shaped header nodes, rebuilt from their remaining items once the
#: lifetimes are gone: (opening token, separator, closing token).
_RUST_HEADER_LISTS = {
    "type_parameters": ("<", ",", ">"), "type_arguments": ("<", ",", ">"),
    "where_clause": ("where", ",", ""), "trait_bounds": (":", "+", ""),
    "bounded_type": ("", "+", ""),
}


def _rust_header_tokens(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The tokens of an impl-header node, its lifetimes left out.

    A list (type parameters or arguments, bounds, a ``where`` clause) is
    rebuilt from the items that remain, and dropped when none does
    (``Foo<'a>`` -> ``Foo``); a ``where`` predicate on a lifetime, or left
    with no bound (``T: 'a``), is dropped. Tokens, not text: a header hashes
    the same however it is spaced.
    """
    if node.type in _RUST_HEADER_DROPPED:
        return []
    if node.type in _RUST_HEADER_LISTS:
        opening, separator, closing = _RUST_HEADER_LISTS[node.type]
        items = [t for c in node.named_children if (t := _rust_header_tokens(c, source))]
        if not items:
            return []
        tokens = [opening] if opening else []
        for index, item in enumerate(items):
            tokens.extend([separator, *item] if index else item)
        return [*tokens, closing] if closing else tokens
    if node.type == "where_predicate":
        bounds = node.child_by_field_name("bounds")
        if bounds is None or not _rust_header_tokens(bounds, source):
            return []
    if node.child_count == 0:
        return [node_text(node, source)]
    return [t for c in node.children for t in _rust_header_tokens(c, source)]


def _rust_impl_label(impl: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The header of a non-plain ``impl`` block, or ``None`` for a plain one.

    Two impl blocks of one type may each define a member of the same name
    and signature when their headers differ: the self type's arguments
    (``impl Foo<A>`` / ``impl Foo<B>``), a bound (``impl<T: X> Foo<T>`` /
    ``impl<T: Y> Foo<T>``), a ``where`` clause, the trait (``impl Display
    for Foo`` / ``impl Debug for Foo``, each with its ``fmt``), or a
    reference self type (``impl Tr for &Foo``). Through scheme v15 a member
    hashed ``Owner::name`` only, so those tied and the within-file occurrence
    split told them apart by order.

    The label is the header's tokens (every child of the block but its body,
    :func:`_rust_header_tokens`, so lifetimes and comments are left out),
    each path written through the file's ``use`` declarations
    (:func:`_rust_canonical_paths`), joined by one space, with the block's own type and ``const`` parameters
    written as their position, as a declaration's own clause is (WI-bubak):
    ``impl<'a, T: X> Tr for &'a Foo<T>`` -> ``impl < $0 : X > Tr for & Foo <
    $0 >``, so renaming one moves no id. A name after ``::`` is a member, not
    the parameter, and is kept. A block that is PLAIN once its lifetimes are
    gone -- no parameters, no trait, no ``where`` clause, a bare type name as
    its self type (``impl Foo``, ``impl<'a> Foo<'a>``) -- has no label, so
    its members hash what they did.
    """
    tokens = [t for i, c in enumerate(impl.children) if impl.field_name_for_child(i) != "body"
              for t in _rust_header_tokens(c, source)]
    if impl.child_by_field_name("trait") is None and tokens[0] == "impl" and all(
            t == "::" or t.isidentifier() for t in tokens[1:]):
        return None
    params = impl.child_by_field_name("type_parameters")
    declared = [
        c.child_by_field_name("name") for c in (params.named_children if params is not None else [])
        if c.type != "lifetime_parameter"
    ]
    names = {node_text(n, source): f"${i}" for i, n in enumerate(n for n in declared if n is not None)}
    return " ".join(_rust_canonical_paths(
        [names.get(t, t) if i == 0 or tokens[i - 1] != "::" else t
         for i, t in enumerate(tokens)]))


#: Keywords a header path can follow with no space (``impl ::std::X``,
#: ``for ::a::B``, ``dyn ::a::B``): a ``::`` after one opens a root path.
_RUST_PATH_KEYWORDS = frozenset({"impl", "for", "dyn", "as", "where", "mut", "const", "unsafe"})

#: The tokens a type starts after, so a ``::`` after one opens a root path
#: (``<::a::B>``, ``T: ::a::B``); after any other (``$0 :: Target``, a
#: positional type parameter's associated type) it continues a path.
_RUST_ROOT_AFTER = frozenset({*_RUST_PATH_KEYWORDS, "<", ",", "(", "[", "&", "+", "=", ":", "*", "->"})


def _rust_canonical_paths(tokens: list[str]) -> list[str]:
    """``tokens`` with each path (``fmt :: Display``) written through the
    file's ``use`` declarations (:func:`_rust_type_names`): ``impl fmt::Display
    for X`` under ``use std::fmt`` and ``impl std::fmt::Display for X`` are one
    header (WI-palus), and so is ``impl ::std::fmt::Display for X`` (a path
    from the crate root, WI-juzom)."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        rooted = (tokens[i] == "::" and i + 1 < len(tokens) and tokens[i + 1].isidentifier()
                  and (not i or tokens[i - 1] in _RUST_ROOT_AFTER))
        if not rooted and (not tokens[i].isidentifier() or (i and tokens[i - 1] == "::")
                           or (tokens[i] in _RUST_PATH_KEYWORDS and tokens[i + 1:i + 2] == ["::"])):
            out.append(tokens[i])
            i += 1
            continue
        start = i + 1 if rooted else i
        end = start + 1
        while end + 1 < len(tokens) and tokens[end] == "::" and tokens[end + 1].isidentifier():
            end += 2
        path = canonical_type_names(("::" if rooted else "") + "::".join(tokens[start:end:2]))
        out.extend(t for t in " :: ".join(path.split("::")).split(" ") if t)
        i = end
    return out


def rust_hashed_qualified_name(
    node: "tree_sitter.Node", source: bytes, owner: Optional[str], name: str,
) -> str:
    """``scope::owner::name`` over :func:`_rust_hash_scope`: the qualified
    name a Rust callable or member hashes. Public because ``rust_scip`` must
    hash exactly this for the same item."""
    return "::".join((*_rust_hash_scope(node, source), *((owner,) if owner else ()), name))


def _make_rust_qualified_name(
    mod_path: list[str], impl_target: Optional[str], name: str
) -> str:
    """Build a Rust qualified name from mod path + impl target + symbol name.

    Examples:
        - top-level function: ``func_name``
        - method on a type: ``ImplType::method``
        - function inside a mod: ``mod_path::func_name``
        - method inside a mod: ``mod_path::ImplType::method``
    """
    sep = separator_for_language("rust")  # "::"
    parts: list[str] = list(mod_path)
    if impl_target:
        parts.append(impl_target)
    parts.append(name)
    return sep.join(parts)


def _get_impl_target(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Walk up the tree to find the enclosing impl block's target type.

    Args:
        node: The current node.
        source: Source bytes for extracting text.

    Returns:
        The impl target type name, or None if not inside an impl block.
    """
    current = node.parent
    while current is not None:
        if current.type == "impl_item":
            type_node = _find_child_by_field(current, "type")
            if type_node:
                return _extract_base_type_name(type_node, source)
        current = current.parent
    return None


def _get_trait_owner(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Name of the enclosing ``trait_item``, for a member DECLARED in the trait.

    Deliberately separate from :func:`_get_impl_target` rather than folded into
    it. That helper has six callers, most of them in call/receiver resolution
    (``impl_target`` answers "what type is `self` here?"), and a trait is not a
    type a receiver can be — widening it would silently change how those sites
    resolve. This one is used only by the symbol-emission paths, where the
    question is the different one of "what container owns this member?".

    Stops at the first ``impl_item`` and returns ``None``: in
    ``impl Drawable for Service`` the methods belong to **Service**, not to
    Drawable, which is what the impl path emits.
    """
    current = node.parent
    while current is not None:
        if current.type == "impl_item":
            return None
        if current.type == "trait_item":
            name_node = _find_child_by_field(current, "name")
            return node_text(name_node, source) if name_node else None
        current = current.parent
    return None


def _enclosing_foreign_block(
    node: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The ``extern`` block DIRECTLY declaring ``node``, or ``None`` (INV-lopus).

    A foreign item's parent is the block's ``declaration_list`` and that list's
    parent is the ``foreign_mod_item``. Only the direct shape counts: a
    ``function_signature_item`` anywhere else is a trait contract
    (:func:`_get_trait_owner`), and Rust allows no other nesting inside an
    ``extern`` block.
    """
    parent = node.parent
    if parent is None or parent.type != "declaration_list":
        return None
    block = parent.parent
    if block is None or block.type != "foreign_mod_item":
        return None
    return block


#: ``key = value`` inside a ``#[wasm_bindgen(...)]`` / ``#[link(...)]``
#: attribute, or the whole of ``#[link_name = "..."]``. A value is a string
#: literal, a bare path, or (``js_namespace`` only) a bracketed list of strings.
_ATTR_KEY_VALUE = re.compile(
    r'\b(?P<key>js_namespace|js_name|module|name|link_name)\s*=\s*'
    r'(?P<value>\[[^\]]*\]|"[^"]*"|[A-Za-z_][A-Za-z0-9_:]*)'
)


def _attr_values(attr_text: str, head: str) -> dict[str, str]:
    """``key -> value`` for the attribute ``#[head(...)]`` or ``#[head = ...]``.

    A list value (``["window", "document"]``) is joined with ``.``: the JS
    namespace path it spells. Quotes are stripped. Another attribute returns
    an empty map.
    """
    body = attr_text.strip()[2:-1].strip()  # inside #[ ... ]
    if not (body == head or body.startswith((f"{head}(", f"{head} ", f"{head}="))):
        return {}
    if head != "link_name":  # its key IS its head: ``link_name = "x"``
        body = body[len(head):]
    out: dict[str, str] = {}
    for m in _ATTR_KEY_VALUE.finditer(body):
        value = m.group("value")
        if value.startswith("["):
            value = ".".join(re.findall(r'"([^"]*)"', value))
        out[m.group("key")] = value.strip('"')
    return out


def _foreign_import_binding(
    block: "tree_sitter.Node",
    item: "tree_sitter.Node",
    source: bytes,
) -> dict[str, str]:
    """What a foreign declaration binds to, as the source states it (INV-lopus).

    Recorded on the symbol as ``meta["ffi_import"]`` so the binding is a FACT on
    the graph rather than something a consumer re-parses:

    * ``abi`` -- the block's ABI string; ``extern { }`` with none is ``"C"``,
      which is the Rust reference's default.
    * ``js_namespace`` / ``foreign_name`` -- ``#[wasm_bindgen(js_namespace = X,
      js_name = y)]`` on the item: loro's ``now`` is JavaScript's ``Date.now``.
      A list namespace (``["window", "document"]``) is joined with ``.``.
    * ``js_module`` -- ``#[wasm_bindgen(module = "m")]`` on the block.
    * ``link`` -- ``#[link(name = "m")]`` on the block: the native library.
    * ``foreign_name`` -- ``#[link_name = "cos"]`` on the item.

    Only keys the source states are present (absent is not empty). Nothing here
    CLASSIFIES the call: a foreign declaration names no catalogued Rust module,
    and choosing the foreign catalogue from this binding is a separate question.
    """
    binding: dict[str, str] = {"abi": "C"}
    modifier = find_child_by_type(block, "extern_modifier")
    abi_node = (
        find_child_by_type(modifier, "string_literal") if modifier else None
    )
    content = (
        find_child_by_type(abi_node, "string_content") if abi_node else None
    )
    if content is not None:
        binding["abi"] = node_text(content, source)
    for text in _preceding_attribute_texts(block, source):
        link = _attr_values(text, "link")
        if "name" in link:
            binding["link"] = link["name"]
        wasm = _attr_values(text, "wasm_bindgen")
        if "module" in wasm:
            binding["js_module"] = wasm["module"]
    for text in _preceding_attribute_texts(item, source):
        wasm = _attr_values(text, "wasm_bindgen")
        if "js_namespace" in wasm:
            binding["js_namespace"] = wasm["js_namespace"]
        if "js_name" in wasm:
            binding["foreign_name"] = wasm["js_name"]
        link_name = _attr_values(text, "link_name")
        if "link_name" in link_name:
            binding["foreign_name"] = link_name["link_name"]
    return binding


def _preceding_attribute_texts(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """The raw ``#[...]`` texts of the attributes written on ``node``, in order
    (:func:`_preceding_attribute_items`). Shared by
    :func:`_extract_rust_annotations` (which parses each) and
    :func:`_foreign_import_binding` (which needs the raw text, since
    ``#[link_name = "x"]`` and ``js_namespace = ["a", "b"]`` are shapes the
    simple parser does not model).
    """
    return [node_text(item, source) for item in _preceding_attribute_items(node)]


def _preceding_attribute_items(node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The ``attribute_item`` nodes written on ``node``, in order.

    Rust attributes appear as ``attribute_item`` siblings immediately before
    the declaration they apply to; a comment does not break the chain, any
    other node does.
    """
    if node.parent is None:  # pragma: no cover - defensive
        return []

    # Find this node's index in parent's children
    parent = node.parent
    node_index = -1
    for i, child in enumerate(parent.children):
        if child == node:
            node_index = i
            break

    if node_index < 0:
        return []  # pragma: no cover

    items: list["tree_sitter.Node"] = []
    # Walk backwards from this node collecting attribute_items
    # Stop when we hit a non-attribute (another declaration, etc.)
    for i in range(node_index - 1, -1, -1):
        sibling = parent.children[i]
        if sibling.type == "attribute_item":
            items.append(sibling)
        elif sibling.type == "line_comment":
            # Skip comments, they don't break the attribute chain
            continue  # pragma: no cover - rare edge case
        else:
            # Any other node type breaks the chain
            break

    # Reverse to maintain source order (we walked backwards)
    items.reverse()
    return items


def _extract_rust_annotations(
    node: "tree_sitter.Node", source: bytes
) -> list[dict[str, object]]:
    """Extract Rust attributes from preceding siblings of a node.

    Rust attributes like #[get("/path")] or #[derive(Debug)] appear as
    `attribute_item` siblings immediately before the declaration they apply to.

    Args:
        node: The declaration node (function_item, struct_item, etc.)
        source: Source bytes for extracting text.

    Returns:
        List of annotation dicts: [{"name": str, "args": list, "kwargs": dict}]
    """
    annotations: list[dict[str, object]] = []
    for attr_text in _preceding_attribute_texts(node, source):
        # Parse the attribute: #[name(args)] or #[path::to::name(args)]
        ann = _parse_rust_attribute(attr_text)
        if ann:
            annotations.append(ann)
    return annotations


def _parse_rust_attribute(attr_text: str) -> Optional[dict[str, object]]:
    """Parse a Rust attribute string into annotation dict.

    Examples:
        #[get("/path")]         -> {"name": "get", "args": ["/path"], "kwargs": {}}
        #[actix_web::get("/")]  -> {"name": "actix_web::get", "args": ["/"], "kwargs": {}}
        #[derive(Debug, Clone)] -> {"name": "derive", "args": ["Debug", "Clone"], "kwargs": {}}
        #[route("/", method = "GET")] -> {"name": "route", "args": ["/"], "kwargs": {"method": "GET"}}

    Args:
        attr_text: Raw attribute text including #[ and ]

    Returns:
        Parsed annotation dict or None if parsing fails.
    """
    # Strip #[ and ] from outer wrapper
    text = attr_text.strip()
    if text.startswith("#[") and text.endswith("]"):
        text = text[2:-1]
    else:
        return None  # pragma: no cover

    # Find the name (before any parentheses)
    paren_pos = text.find("(")
    if paren_pos == -1:
        # No arguments: #[test] or #[cfg(test)]
        return {"name": text.strip(), "args": [], "kwargs": {}}

    name = text[:paren_pos].strip()
    args_str = text[paren_pos + 1:-1] if text.endswith(")") else ""

    # Parse arguments - handle both positional and named
    args: list[str] = []
    kwargs: dict[str, str] = {}

    if args_str:
        # Simple parsing: split by comma, handle quotes
        # This handles common cases like ("/path") or ("/", method = "GET")
        current_arg = ""
        in_string = False
        string_char = ""

        for char in args_str:
            if char in ('"', "'") and not in_string:
                in_string = True
                string_char = char
                current_arg += char
            elif char == string_char and in_string:
                in_string = False
                current_arg += char
            elif char == "," and not in_string:
                arg = current_arg.strip()
                if arg:
                    _add_rust_arg(arg, args, kwargs)
                current_arg = ""
            else:
                current_arg += char

        # Handle last argument
        arg = current_arg.strip()
        if arg:
            _add_rust_arg(arg, args, kwargs)

    return {"name": name, "args": args, "kwargs": kwargs}


def _add_rust_arg(arg: str, args: list[str], kwargs: dict[str, str]) -> None:
    """Add a parsed argument to either args or kwargs list.

    Args:
        arg: The argument string (might be positional or named)
        args: List to append positional args to
        kwargs: Dict to add named args to
    """
    # Check if it's a named argument (contains = outside of string)
    eq_pos = -1
    in_string = False
    for i, char in enumerate(arg):
        if char in ('"', "'"):
            in_string = not in_string
        elif char == "=" and not in_string:
            eq_pos = i
            break

    if eq_pos > 0:
        # Named argument
        key = arg[:eq_pos].strip()
        value = arg[eq_pos + 1:].strip()
        # Strip quotes from value
        if (value.startswith('"') and value.endswith('"')) or \
           (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        kwargs[key] = value
    else:
        # Positional argument - strip quotes
        if (arg.startswith('"') and arg.endswith('"')) or \
           (arg.startswith("'") and arg.endswith("'")):
            arg = arg[1:-1]
        args.append(arg)


def _extract_modifiers_rust(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract visibility modifiers from a Rust declaration node.

    Rust tree-sitter uses a ``visibility_modifier`` child node containing
    ``pub`` optionally followed by a scope like ``(crate)`` or ``(super)``.
    Items without ``visibility_modifier`` are private by default.

    Returns e.g. ``["pub"]``, ``["pub(crate)"]``, or ``[]`` (private).
    """
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "visibility_modifier":
            vis_text = child.text.decode("utf-8", errors="replace") if child.text else "pub"
            modifiers.append(vis_text)
    return modifiers


def _enclosing_impl_block_annotations(
    node: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """Collect annotations from the nearest enclosing ``impl_item`` block.

    Rust attribute macros applied to an ``impl`` block (``#[pymethods]``,
    ``#[async_trait]``, ``#[tonic::async_trait]``, ``#[wasm_bindgen]``,
    …) carry semantics that the language inherits to every method
    declared inside the block. Per-function attribute extraction
    misses that inherited annotation (each method's preceding-sibling
    chain only contains attributes immediately above the ``fn``).

    The motivating case is PyO3's ``#[pymethods]``: without the
    propagation, the pyffi linker's PyO3 detector misses the methods of a
    ``#[pymethods]`` impl block, breaking Python→Rust FFI chain tracing
    through the bridge (WI-tijim).

    Mirrors :func:`_is_inside_cfg_test`'s walk-up-to-container pattern.
    Returns annotations in source order from the nearest impl outward
    (so a method inside ``impl<T> impl Outer { impl Inner { fn m() {} } }``
    would pick up Inner's attributes first; in practice impl blocks
    do not nest in Rust, so the loop runs at most once).
    """
    annotations: list[dict[str, object]] = []
    ancestor = node.parent
    while ancestor is not None:
        if ancestor.type == "impl_item":
            annotations.extend(_extract_rust_annotations(ancestor, source))
        ancestor = ancestor.parent
    return annotations


def _is_inside_cfg_test(
    node: "tree_sitter.Node", source: bytes,
) -> bool:
    """Check whether *node* is nested inside a ``#[cfg(test)]`` module.

    Walks ancestor nodes looking for a ``mod_item`` whose preceding sibling
    attributes include ``#[cfg(test)]``.  This catches the idiomatic Rust
    pattern::

        #[cfg(test)]
        mod tests {
            fn helper() { ... }   // <-- should be marked as test code
        }

    Individual functions already carry their own ``#[test]`` annotation, but
    helper functions and other items inside the module do not.  This function
    bridges that gap so that ``is_test_node`` in the slicer correctly
    excludes them from production slices.
    """
    ancestor = node.parent
    while ancestor is not None:
        if ancestor.type == "mod_item":
            for ann in _extract_rust_annotations(ancestor, source):
                name = ann.get("name", "")
                if name == "cfg" and "test" in ann.get("args", []):
                    return True
        ancestor = ancestor.parent
    return False


def _unwrap_deref_type(type_node: "tree_sitter.Node", source: bytes) -> str:
    """Unwrap Deref-implementing wrapper types to get the inner type.

    Recursively strips ``Box<Arc<T>>`` → ``T``.  When the outermost type
    is not a known wrapper (or the node is a plain ``type_identifier``),
    returns the type text as-is.  References (``&T``, ``&mut T``) are
    also unwrapped.

    Args:
        type_node: A tree-sitter type node from a ``field_declaration``.
        source: Source bytes for text extraction.

    Returns:
        The innermost non-wrapper type name string.
    """
    # Reference types: &T, &mut T → unwrap to inner type
    if type_node.type == "reference_type":
        inner = type_node.child_by_field_name("type")
        if inner:
            return _unwrap_deref_type(inner, source)
        return node_text(type_node, source)  # pragma: no cover — defensive

    # Generic type: Box<T>, Arc<Mutex<T>> → check if wrapper
    if type_node.type == "generic_type":
        base = type_node.child_by_field_name("type")
        if base:
            base_name = node_text(base, source)
            if base_name in _RUST_DEREF_WRAPPERS:
                # Find the type_arguments child and extract the first argument
                args_node = find_child_by_type(type_node, "type_arguments")
                if args_node:
                    # ``MutexGuard<'a, T>``: a lifetime is no type.
                    for child in args_node.children:
                        if child.is_named and child.type != "lifetime":
                            return _unwrap_deref_type(child, source)
            return base_name
        return node_text(type_node, source)  # pragma: no cover — defensive

    # type_identifier: plain type name
    if type_node.type == "type_identifier":
        return node_text(type_node, source)

    # scoped_type_identifier: e.g. std::sync::Mutex
    if type_node.type == "scoped_type_identifier":
        return node_text(type_node, source)

    return node_text(type_node, source)


def _extract_struct_field_types(
    tree: "tree_sitter.Tree", source: bytes,
) -> dict[str, dict[str, str]]:
    """Extract field name → type mappings from struct declarations.

    Walks all ``struct_item`` nodes and their ``field_declaration_list``
    children. Wrapper types (``Box``, ``Arc``, etc.) are unwrapped via
    ``_unwrap_deref_type`` so the registry contains effective dispatch types.

    Tuple structs (``struct Foo(Bar)``) register their fields by POSITION
    (``"0"``, ``"1"``, ...), the names ``self.0.method()`` uses. With no field
    type, ``self.0.push(x)`` would fall to the short-name fallback and bind a
    first-party ``push`` (WI-lirik).

    Args:
        tree: Parsed tree-sitter tree for a single file.
        source: Source bytes for text extraction.

    Returns:
        Mapping of struct_name → {field_name → type_name}.
    """
    result: dict[str, dict[str, str]] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "struct_item":
            continue
        name_node = node.child_by_field_name("name")
        if not name_node:
            continue  # pragma: no cover — defensive; struct_item always has name
        struct_name = node_text(name_node, source)

        fields: dict[str, str] = {}
        body = find_child_by_type(node, "field_declaration_list")
        if not body:
            ordered = find_child_by_type(node, "ordered_field_declaration_list")
            if ordered is not None:
                types = [c for c in ordered.children if c.is_named and c.type not in (
                    "visibility_modifier", "attribute_item",
                )]
                fields = {str(i): _unwrap_deref_type(t, source) for i, t in enumerate(types)}
        else:
            for child in body.children:
                if child.type != "field_declaration":
                    continue
                field_name_node = child.child_by_field_name("name")
                field_type_node = child.child_by_field_name("type")
                if field_name_node and field_type_node:
                    fname = node_text(field_name_node, source)
                    fields[fname] = _unwrap_deref_type(field_type_node, source)

        if fields:
            result[struct_name] = fields

    return result


def _is_rust_module_level_const(node: "tree_sitter.Node") -> bool:
    """True when a ``const_item`` / ``static_item`` is a MODULE-level value
    binding — directly at file scope (``source_file``) or inside a ``mod`` block
    (``declaration_list`` of a ``mod_item``). Excludes function-body locals
    (parent ``block``) and impl-/trait-associated consts (``declaration_list`` of
    an ``impl_item`` / ``trait_item``), mirroring the module-level-only contract
    of the other variable emitters (WI-jusus F5)."""
    parent = node.parent
    if parent is None:  # pragma: no cover - items always have a parent
        return False
    if parent.type == "source_file":
        return True
    if parent.type == "declaration_list" and parent.parent is not None:
        return parent.parent.type == "mod_item"
    return False


#: The prelude's types and traits (every edition's ``std::prelude``, and the
#: 2021 edition's additions) by the ``core`` or ``alloc`` module that defines
#: them; ``std`` re-exports each module under the same name (read from the standard library sources of
#: rustc 1.94.0: ``library/core/src/prelude/{v1,mod}.rs``,
#: ``library/std/src/prelude/v1.rs``). ``Debug`` and ``Hash`` there are the
#: derive macros, not the traits, and are left out.
_RUST_PRELUDE_PATHS: dict[str, tuple[str, ...]] = {
    "core::marker": ("Copy", "Send", "Sized", "Sync", "Unpin"),
    "core::ops": ("Drop", "Fn", "FnMut", "FnOnce", "AsyncFn", "AsyncFnMut", "AsyncFnOnce"),
    "core::clone": ("Clone",),
    "core::cmp": ("Eq", "Ord", "PartialEq", "PartialOrd"),
    "core::convert": ("AsMut", "AsRef", "From", "Into", "TryFrom", "TryInto"),
    "core::default": ("Default",),
    "core::iter": ("DoubleEndedIterator", "ExactSizeIterator", "Extend", "IntoIterator",
                   "Iterator", "FromIterator"),
    "core::option": ("Option",),
    "core::result": ("Result",),
    "alloc::borrow": ("ToOwned",),
    "alloc::boxed": ("Box",),
    "alloc::string": ("String", "ToString"),
    "alloc::vec": ("Vec",),
}

#: The node types that declare a name in a Rust file's type namespace.
_RUST_TYPE_DECLARATION_NODES = frozenset({
    "struct_item", "enum_item", "union_item", "trait_item", "type_item", "mod_item",
})


def _rust_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's ``use`` declarations make a path mean (WI-palus,
    scheme v17).

    Bound: what each ``use`` binds (:func:`_use_tree_bindings`, the same walk
    as :func:`_extract_use_aliases`: ``use std::fmt;`` binds ``fmt``, ``use
    a::B as C;`` binds ``C``, a glob nothing), so ``fmt::Display`` is hashed
    as ``std::fmt::Display``. A ``use`` inside a function or ``mod`` block is
    read with the file's; a name two of them bind to different paths is bound
    to neither. Defaults: the prelude (:data:`_RUST_PRELUDE_PATHS`), so
    ``std::option::Option`` is hashed as ``Option``. Declared: every struct,
    enum, union, trait, type alias and module the file declares, which keeps
    its name. A ``'`` opens no string (a lifetime). A path from the crate
    root (``::std::fmt::Display``) is the path without the root unless the
    file declares its head or binds it to another path (WI-juzom, scheme v19).
    """
    bindings: list[tuple[str, str]] = []
    for node in iter_tree(tree.root_node):
        if node.type == "use_declaration":
            bound: dict[str, str] = {}
            for child in node.named_children:
                _use_tree_bindings(child, "", source, bound)
            bindings.extend(bound.items())
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in _RUST_TYPE_DECLARATION_NODES:
            name = node.child_by_field_name("name")
            if name is not None:
                declared.add(node_text(name, source))
    defaults = {
        f"{crate}::{module.split('::', 1)[1]}::{name}": name
        for module, names in _RUST_PRELUDE_PATHS.items() for name in names
        for crate in (module.split("::", 1)[0], "std")
    }
    return file_type_names(
        bindings, declared=declared, defaults=defaults, separator="::", quotes='"',
        root="::", root_optional=True)


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
) -> FileAnalysis:
    """Extract symbols from a single Rust file, each type a stable id hashes
    written through the file's ``use`` declarations (:func:`_rust_type_names`)."""
    with resolving_type_names(_rust_type_names(tree, source)):
        return _extract_parsed_symbols(tree, source, file_path, run_id)


def _extract_parsed_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
) -> FileAnalysis:
    """Extract symbols from a single Rust file.

    Uses iterative tree traversal to avoid RecursionError on deeply nested code.
    """
    analysis = FileAnalysis()
    # File-identity anchor for this file's symbols (WI-bokab). ``file_path`` is
    # the repo-relative path (the extract override passes ``rel_path``). Folded into
    # make_typed_stable_id's containing slot so same-name functions/methods in
    # different files hash distinctly. MUST byte-match rust_scip's anchor for the same
    # file (WI-zakub parity) — both use make_file_stable_id("rust", normalize_path(p)).
    file_stable_id = make_file_stable_id("rust", normalize_path(file_path))

    for node in iter_tree(tree.root_node):
        # Function declaration
        if node.type == "function_item":
            name_node = _find_child_by_field(node, "name")
            if name_node:
                func_name = node_text(name_node, source)
                impl_target = _get_impl_target(node, source)
                # A trait method with a DEFAULT BODY parses as a
                # `function_item` inside the `trait_item`, so it arrives here
                # with no impl target. Emitted as a bare `function` it would be
                # indistinguishable from a module-level free function, and
                # unrooted by the containment linker (whose parent extraction
                # needs a separator in the name). The trait owns it (WI-duguk).
                owner = impl_target or _get_trait_owner(node, source)
                if owner:
                    full_name = f"{owner}::{func_name}"
                    kind = "method"
                else:
                    full_name = func_name
                    kind = "function"

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract function signature
                signature = _extract_rust_signature(node, source)

                # Extract annotations for YAML pattern matching
                annotations = _extract_rust_annotations(node, source)

                # Inherit annotations from the enclosing impl block. PyO3
                # attribute macros (``#[pymethods]``) and async-trait
                # wrappers go on the impl, not on each method (WI-tijim).
                if impl_target:
                    for ann in _enclosing_impl_block_annotations(node, source):
                        if ann not in annotations:
                            annotations.append(ann)

                # Inherit #[cfg(test)] from enclosing module so slicer
                # can exclude helper functions inside test modules.
                if _is_inside_cfg_test(node, source):
                    cfg_test_ann = {
                        "name": "cfg", "args": ["test"], "kwargs": {},
                    }
                    if cfg_test_ann not in annotations:
                        annotations = [*annotations, cfg_test_ann]

                meta: dict[str, object] | None = None
                if annotations:
                    meta = {"annotations": annotations}
                declared_return = _rust_written_return_type(node, source)
                if declared_return is not None:
                    meta = meta or {}
                    meta["return_type"] = declared_return
                if kind == "method" and not _rust_takes_self(node):
                    # An associated function: called by its path, never by
                    # ``v.f()`` (``_rust_takes_self``).
                    meta = meta or {}
                    meta["static"] = True

                modifiers = _extract_modifiers_rust(node, source)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = normalize_rust_signature(signature)
                stable_id = make_typed_stable_id(
                    kind, norm_sig, visibility_from_modifiers(modifiers),
                    name=func_name,
                    qualified_name=rust_hashed_qualified_name(node, source, owner, func_name),
                    file_stable_id=file_stable_id,
                    is_async=declares_async(node),
                ) if norm_sig else None

                mod_path = _get_rust_mod_path(node, source)
                # ADR-0036 Ruling 1: the name slot is the sanitized name.
                # Rust impl-method names use ``::`` (``MyStruct::method``);
                # make_symbol_id folds each ``:`` to ``.`` (``MyStruct..method``)
                # as it does for every producer, while Symbol.name and
                # Symbol.qualified_name keep the native ``::`` form.
                symbol = Symbol(
                    id=make_symbol_id("rust", str(file_path), start_line, end_line, full_name, kind),
                    name=full_name,
                    kind=kind,
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, "rust"),
                    meta=meta,
                    modifiers=modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in modifiers,
                    qualified_name=_make_rust_qualified_name(mod_path, owner, func_name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "rust"),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[func_name] = symbol
                analysis.symbol_by_name[full_name] = symbol

                # Populate the return-type registry so Pass 2 var_types
                # inference can chain through ``let x = receiver.method()``
                # (WI-titor). Keyed by qualified name (``Receiver::method``)
                # for methods and bare name for free functions; first
                # writer wins downstream.
                ret_name = _extract_rust_return_type_name(signature)
                if ret_name:
                    analysis.method_return_types[full_name] = ret_name

        # Struct declaration
        elif node.type == "struct_item":
            name_node = _find_child_by_field(node, "name")
            if name_node:
                struct_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract annotations for YAML pattern matching (e.g., derive macros)
                annotations = _extract_rust_annotations(node, source)
                if _is_inside_cfg_test(node, source):
                    cfg_test_ann = {
                        "name": "cfg", "args": ["test"], "kwargs": {},
                    }
                    if cfg_test_ann not in annotations:
                        annotations = [*annotations, cfg_test_ann]
                meta = {"annotations": annotations} if annotations else None

                struct_modifiers = _extract_modifiers_rust(node, source)
                mod_path = _get_rust_mod_path(node, source)
                type_scope = _rust_hash_scope(node, source)
                symbol = Symbol(
                    id=make_symbol_id("rust", str(file_path), start_line, end_line, struct_name, "struct"),
                    name=struct_name,
                    kind="struct",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    # The table formula over the enclosing mods and functions
                    # (the backstop's own value at top level; INV-fabih).
                    stable_id=scoped_table_stable_id(
                        kind="struct", lang="rust", path=file_path,
                        name=struct_name, scope=type_scope,
                    ),
                    meta=meta,
                    modifiers=struct_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in struct_modifiers,
                    qualified_name=_make_rust_qualified_name(mod_path, None, struct_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[struct_name] = symbol

                # Emit a kind="field" Symbol per NAMED struct field (WI-jusus,
                # emission parity). Tuple structs (`struct W(i32)`) have no
                # field_declaration_list (positional fields) -> no field symbols.
                body = find_child_by_type(node, "field_declaration_list")
                for fdecl in body.children if body else ():
                    if fdecl.type != "field_declaration":
                        continue
                    fname_node = fdecl.child_by_field_name("name")
                    if fname_node is None:
                        continue  # pragma: no cover - a named field always has a name
                    ftype_node = fdecl.child_by_field_name("type")
                    fname = node_text(fname_node, source)
                    ftype = node_text(ftype_node, source) if ftype_node is not None else None
                    f_modifiers = _extract_modifiers_rust(fdecl, source)
                    # Rust member names use ``::`` (like impl methods,
                    # ``MyStruct::method``); make_symbol_id sanitizes the name
                    # slot (ADR-0036 Ruling 1: each ``:`` becomes ``.``).
                    f_full = f"{struct_name}::{fname}"
                    f_start = fdecl.start_point[0] + 1
                    f_end = fdecl.end_point[0] + 1
                    f_qualified = _make_rust_qualified_name(mod_path, struct_name, fname)
                    f_sym = Symbol(
                        id=make_symbol_id("rust", str(file_path), f_start, f_end, f_full, "field"),
                        name=f_full,
                        kind="field",
                        language="rust",
                        path=str(file_path),
                        span=Span(
                            start_line=f_start,
                            end_line=f_end,
                            start_col=fdecl.start_point[1],
                            end_col=fdecl.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        modifiers=f_modifiers,
                        signature=ftype,
                        stable_id=make_typed_stable_id(
                            "field", canonical_type_names(ftype or ""),
                            visibility_from_modifiers(f_modifiers),
                            name=fname,
                            qualified_name=rust_guarded_name(fdecl, source, type_scope, f_full),
                            file_stable_id=file_stable_id,
                        ),
                        line_span=f_end - f_start + 1,
                        is_exported="pub" in f_modifiers,
                        qualified_name=f_qualified,
                    )
                    analysis.add_symbol(f_sym, node)
                    analysis.symbol_by_name[f_full] = f_sym

        # Module-level const / static: one Symbol for each top-level or
        # mod-level value binding (WI-jusus, emission parity). Function-body
        # locals and impl-/trait-associated consts are excluded (see
        # _is_rust_module_level_const). A ``const`` item is the registry's
        # ``const`` kind and a ``static`` (``static mut`` too) stays
        # ``variable``: a static is a place with an address, a const is a
        # value inlined at each use. rust-analyzer's SCIP draws the same line
        # (``Constant`` vs ``StaticVariable``). The kind is a stable_id input,
        # so the const/variable split is part of identity (stable-id v15).
        elif node.type in ("const_item", "static_item") and _is_rust_module_level_const(node):
            name_node = _find_child_by_field(node, "name")
            if name_node:
                v_kind = "const" if node.type == "const_item" else "variable"
                var_name = node_text(name_node, source)
                type_node = _find_child_by_field(node, "type")
                var_type = node_text(type_node, source) if type_node is not None else None
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                v_modifiers = _extract_modifiers_rust(node, source)
                mod_path = _get_rust_mod_path(node, source)
                v_qualified = _make_rust_qualified_name(mod_path, None, var_name)
                v_sym = Symbol(
                    id=make_symbol_id("rust", str(file_path), start_line, end_line, var_name, v_kind),
                    name=var_name,
                    kind=v_kind,
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    modifiers=v_modifiers,
                    meta=(
                        {"constructed_from": _rs_cf}
                        if (_rs_cf := constructed_from_callee(
                            _find_child_by_field(node, "value"), source))
                        else None
                    ),
                    signature=var_type,
                    stable_id=make_typed_stable_id(
                        v_kind, canonical_type_names(var_type or ""),
                        visibility_from_modifiers(v_modifiers),
                        name=var_name,
                        qualified_name=rust_hashed_qualified_name(node, source, None, var_name),
                        file_stable_id=file_stable_id,
                    ),
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in v_modifiers,
                    qualified_name=v_qualified,
                )
                analysis.add_symbol(v_sym)
                analysis.symbol_by_name[var_name] = v_sym

        # Module-level type alias: ``pub type R<T> = Result<T, E>;`` is a
        # declaration, which the SCIP backend reports too (WI-bamar).
        # Module level only, by the const rule:
        # an impl's ``type Item = u32;`` is an associated type, and a trait's
        # ``type Item;`` is not a ``type_item`` at all.
        elif node.type == "type_item" and _is_rust_module_level_const(node):
            name_node = _find_child_by_field(node, "name")
            if name_node:
                alias_name = node_text(name_node, source)
                aliased_node = _find_child_by_field(node, "type")
                aliased = node_text(aliased_node, source) if aliased_node is not None else None
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                a_modifiers = _extract_modifiers_rust(node, source)
                a_qualified = _make_rust_qualified_name(
                    _get_rust_mod_path(node, source), None, alias_name,
                )
                a_sym = Symbol(
                    id=make_symbol_id(
                        "rust", str(file_path), start_line, end_line, alias_name, "type_alias",
                    ),
                    name=alias_name,
                    kind="type_alias",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    modifiers=a_modifiers,
                    signature=aliased,
                    stable_id=make_typed_stable_id(
                        "type_alias", canonical_type_names(aliased or ""),
                        visibility_from_modifiers(a_modifiers),
                        name=alias_name,
                        qualified_name=rust_hashed_qualified_name(node, source, None, alias_name),
                        file_stable_id=file_stable_id,
                    ),
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in a_modifiers,
                    qualified_name=a_qualified,
                )
                analysis.add_symbol(a_sym)
                analysis.symbol_by_name[alias_name] = a_sym

        # Enum declaration
        elif node.type == "enum_item":
            name_node = _find_child_by_field(node, "name")
            if name_node:
                enum_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract annotations for YAML pattern matching
                annotations = _extract_rust_annotations(node, source)
                if _is_inside_cfg_test(node, source):
                    cfg_test_ann = {
                        "name": "cfg", "args": ["test"], "kwargs": {},
                    }
                    if cfg_test_ann not in annotations:
                        annotations = [*annotations, cfg_test_ann]
                meta = {"annotations": annotations} if annotations else None

                enum_modifiers = _extract_modifiers_rust(node, source)
                mod_path = _get_rust_mod_path(node, source)
                type_scope = _rust_hash_scope(node, source)
                symbol = Symbol(
                    id=make_symbol_id("rust", str(file_path), start_line, end_line, enum_name, "enum"),
                    name=enum_name,
                    kind="enum",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=scoped_table_stable_id(
                        kind="enum", lang="rust", path=file_path,
                        name=enum_name, scope=type_scope,
                    ),
                    meta=meta,
                    modifiers=enum_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in enum_modifiers,
                    qualified_name=_make_rust_qualified_name(mod_path, None, enum_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[enum_name] = symbol

                # Emit a kind="field" Symbol per enum variant, the same shape
                # the struct-field loop above uses and the same choice the D
                # and Nim analyzers make (WI-duguk). Without these
                # the enum is a container with nothing in it, so the
                # containment linker roots nothing and `slice --reverse` from
                # the enum returns the container alone. All three variant
                # shapes (unit `Red`, tuple `Green(i32)`, struct
                # `Blue { hue: u8 }`) are the same `enum_variant` node type
                # and differ only in the body they carry, which is why one
                # branch covers them.
                variant_list = find_child_by_type(node, "enum_variant_list")
                for variant in variant_list.children if variant_list else ():
                    if variant.type != "enum_variant":
                        continue
                    vname_node = variant.child_by_field_name("name")
                    if vname_node is None:
                        continue  # pragma: no cover - a variant always names
                    vname = node_text(vname_node, source)
                    v_modifiers = _extract_modifiers_rust(variant, source)
                    # ``::`` matches the impl-method convention and is one of
                    # the containment linker's separators; make_symbol_id
                    # sanitizes the name slot (each ``:`` becomes ``.``).
                    v_full = f"{enum_name}::{vname}"
                    v_start = variant.start_point[0] + 1
                    v_end = variant.end_point[0] + 1
                    v_sym = Symbol(
                        id=make_symbol_id(
                            "rust", str(file_path), v_start, v_end,
                            v_full, "field",
                        ),
                        name=v_full,
                        kind="field",
                        language="rust",
                        path=str(file_path),
                        span=Span(
                            start_line=v_start,
                            end_line=v_end,
                            start_col=variant.start_point[1],
                            end_col=variant.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        modifiers=v_modifiers,
                        stable_id=make_typed_stable_id(
                            "field", "",
                            visibility_from_modifiers(v_modifiers),
                            name=vname,
                            qualified_name=rust_guarded_name(variant, source, type_scope, v_full),
                            file_stable_id=file_stable_id,
                        ),
                        line_span=v_end - v_start + 1,
                        # A variant is as public as its enum: Rust has no
                        # per-variant visibility modifier.
                        is_exported="pub" in enum_modifiers,
                        qualified_name=_make_rust_qualified_name(
                            mod_path, enum_name, vname,
                        ),
                    )
                    analysis.add_symbol(v_sym, variant)
                    analysis.symbol_by_name[v_full] = v_sym

        # A trait method with NO default body parses as a
        # `function_signature_item`; without this branch a pure trait contract
        # would have no members at all. It is emitted as a `method` owned by
        # the trait, matching both the impl path (`Service::run`) and the
        # default-bodied trait method handled in the `function_item` branch
        # (WI-duguk). Associated `const`/`type` items are distinct node types
        # and are deliberately not swept in — this is the callable surface.
        elif node.type == "function_signature_item":
            name_node = _find_child_by_field(node, "name")
            trait_owner = _get_trait_owner(node, source)
            foreign_block = _enclosing_foreign_block(node)
            if name_node and foreign_block is not None:
                # A function declared in an ``extern`` block. Without a
                # symbol, a call to it would stay unresolved with the
                # ``external`` slot and the catalogue would match it by SHORT
                # NAME -- a wasm_bindgen ``Date.now`` read as
                # ``std::time::Instant.now`` (INV-lopus). It is a free
                # ``function`` (it has no owner a receiver could be), with the
                # foreign binding the source states in ``meta["ffi_import"]``.
                # Identity is computed as the ``function_item`` branch
                # computes it, so ``rust_scip`` -- which recomputes a stable
                # id for any unowned ``function_signature_item`` -- stays
                # byte-identical.
                f_name = node_text(name_node, source)
                f_start = node.start_point[0] + 1
                f_end = node.end_point[0] + 1
                f_modifiers = _extract_modifiers_rust(node, source)
                f_signature = _extract_rust_signature(node, source)
                f_norm_sig = (
                    normalize_rust_signature(f_signature)
                    if f_signature is not None
                    else None
                )
                f_meta: dict[str, object] = {
                    "ffi_import": _foreign_import_binding(
                        foreign_block, node, source,
                    ),
                }
                f_annotations = _extract_rust_annotations(node, source)
                if f_annotations:
                    f_meta["annotations"] = f_annotations
                f_return = _rust_written_return_type(node, source)
                if f_return is not None:
                    f_meta["return_type"] = f_return
                f_sym = Symbol(
                    id=make_symbol_id(
                        "rust", str(file_path), f_start, f_end, f_name, "function",
                    ),
                    name=f_name,
                    kind="function",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=f_start,
                        end_line=f_end,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    modifiers=f_modifiers,
                    signature=f_signature,
                    stable_id=make_typed_stable_id(
                        "function", f_norm_sig,
                        visibility_from_modifiers(f_modifiers),
                        name=f_name,
                        qualified_name=rust_hashed_qualified_name(node, source, None, f_name),
                        file_stable_id=file_stable_id,
                        is_async=declares_async(node),
                    ) if f_norm_sig else None,
                    docstring=extract_preceding_doc_comment(node, source, "rust"),
                    meta=f_meta,
                    line_span=f_end - f_start + 1,
                    is_exported="pub" in f_modifiers,
                    qualified_name=_make_rust_qualified_name(
                        _get_rust_mod_path(node, source), None, f_name,
                    ),
                )
                analysis.add_symbol(f_sym, node)
                analysis.symbol_by_name[f_name] = f_sym
                # ``ffi::now()`` names it by its module path: register that
                # spelling too, so the full-scoped-name strategy binds it.
                if f_sym.qualified_name and f_sym.qualified_name != f_name:
                    analysis.symbol_by_name[f_sym.qualified_name] = f_sym
            elif name_node and trait_owner:
                sig_name = node_text(name_node, source)
                sig_full = f"{trait_owner}::{sig_name}"
                s_start = node.start_point[0] + 1
                s_end = node.end_point[0] + 1
                s_modifiers = _extract_modifiers_rust(node, source)
                mod_path = _get_rust_mod_path(node, source)
                # Identity is computed exactly as the `function_item` branch
                # does — normalized signature in the type slot, `stable_id=None`
                # when normalization fails — because `rust_scip` recomputes
                # these ids from source for SCIP dedup and the two must be
                # byte-identical (WI-zakub parity, gated by
                # test_rust_scip_stable_id.py).
                s_signature = _extract_rust_signature(node, source)
                s_norm_sig = (
                    normalize_rust_signature(s_signature)
                    if s_signature is not None
                    else None
                )
                sig_sym = Symbol(
                    id=make_symbol_id(
                        "rust", str(file_path), s_start, s_end,
                        sig_full, "method",
                    ),
                    name=sig_full,
                    kind="method",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=s_start,
                        end_line=s_end,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    modifiers=s_modifiers,
                    # The signature IS the whole content of a trait contract.
                    signature=s_signature,
                    meta=_rust_signature_meta(node, source),
                    stable_id=make_typed_stable_id(
                        "method", s_norm_sig,
                        visibility_from_modifiers(s_modifiers),
                        name=sig_name,
                        qualified_name=rust_hashed_qualified_name(
                            node, source, trait_owner, sig_name,
                        ),
                        file_stable_id=file_stable_id,
                        is_async=declares_async(node),
                    ) if s_norm_sig else None,
                    line_span=s_end - s_start + 1,
                    # Reachable exactly when the trait is; a trait method
                    # carries no visibility modifier of its own.
                    is_exported=True,
                    qualified_name=_make_rust_qualified_name(
                        mod_path, trait_owner, sig_name,
                    ),
                )
                analysis.add_symbol(sig_sym, node)
                analysis.symbol_by_name[sig_full] = sig_sym

        # Trait declaration
        elif node.type == "trait_item":
            name_node = _find_child_by_field(node, "name")
            if name_node:
                trait_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract annotations for YAML pattern matching
                annotations = _extract_rust_annotations(node, source)
                meta = {"annotations": annotations} if annotations else None

                trait_modifiers = _extract_modifiers_rust(node, source)
                mod_path = _get_rust_mod_path(node, source)
                symbol = Symbol(
                    id=make_symbol_id("rust", str(file_path), start_line, end_line, trait_name, "trait"),
                    name=trait_name,
                    kind="trait",
                    language="rust",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    modifiers=trait_modifiers,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=scoped_table_stable_id(
                        kind="trait", lang="rust", path=file_path,
                        name=trait_name, scope=_rust_hash_scope(node, source),
                    ),
                    meta=meta,
                    line_span=end_line - start_line + 1,
                    is_exported="pub" in trait_modifiers,
                    qualified_name=_make_rust_qualified_name(mod_path, None, trait_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[trait_name] = symbol

    # Extract struct field types for base-class field type registry.
    # Deref wrappers (Box, Arc, etc.) are unwrapped during extraction
    # so the registry contains effective dispatch types.
    analysis.class_field_types = _extract_struct_field_types(tree, source)

    return analysis


def _extract_axum_usage_contexts(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
) -> list[UsageContext]:
    """Extract UsageContext records for Axum route registrations.

    Detects patterns like:
    - .route("/path", get(handler))
    - .route("/users", post(create_user).get(list_users))

    Returns a list of UsageContext records for YAML pattern matching.
    """
    contexts: list[UsageContext] = []

    # Use a stack-based approach to process nodes iteratively
    stack = [node]
    while stack:
        current = stack.pop()

        for child in current.children:
            stack.append(child)

            # Look for method call .route(...)
            if child.type == "call_expression":
                func_node = _find_child_by_field(child, "function")

                if func_node and func_node.type == "field_expression":
                    field_node = _find_child_by_field(func_node, "field")

                    if field_node and node_text(field_node, source) == "route":
                        # Found .route() call - extract arguments
                        args_node = find_child_by_type(child, "arguments")
                        if not args_node:  # pragma: no cover
                            continue

                        route_path = None
                        for arg in args_node.children:
                            if arg.type == "string_literal" and route_path is None:
                                route_path = node_text(arg, source).strip('"')
                                break

                        if not route_path:  # pragma: no cover
                            continue

                        # Extract handler calls (get(handler), post(handler), etc.)
                        for arg in args_node.children:
                            if arg.type == "call_expression":
                                _extract_handler_usage_contexts(
                                    arg, source, file_path, route_path,
                                    symbol_by_name, contexts
                                )

    return contexts


def _extract_handler_usage_contexts(
    call_node: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    route_path: str,
    symbol_by_name: dict[str, Symbol],
    contexts: list[UsageContext],
) -> None:
    """Extract UsageContext from handler chain like get(handler).post(handler2).

    Iteratively traverses chained method calls.
    """
    current_call = call_node
    while current_call is not None and current_call.type == "call_expression":
        func_node = _find_child_by_field(current_call, "function")
        if not func_node:
            break  # pragma: no cover

        next_call = None
        method_name = None
        handler_name = None

        # Check if this is an HTTP method call like get(handler)
        if func_node.type == "identifier":
            method_name = node_text(func_node, source)
            if method_name in AXUM_HTTP_METHODS:
                args_node = find_child_by_type(current_call, "arguments")
                if args_node:
                    for arg in args_node.children:
                        if arg.type == "identifier":
                            handler_name = node_text(arg, source)
                            break

        # Check for chained methods like get(h1).post(h2)
        elif func_node.type == "field_expression":
            field_node = _find_child_by_field(func_node, "field")
            value_node = _find_child_by_field(func_node, "value")

            if field_node:
                method_name = node_text(field_node, source)
                if method_name in AXUM_HTTP_METHODS:
                    args_node = find_child_by_type(current_call, "arguments")
                    if args_node:
                        for arg in args_node.children:
                            if arg.type == "identifier":
                                handler_name = node_text(arg, source)
                                break

            # Continue traversing the chain
            if value_node and value_node.type == "call_expression":
                next_call = value_node

        # Create UsageContext if we found a valid handler
        if method_name and method_name in AXUM_HTTP_METHODS and handler_name:
            # Try to resolve handler to a symbol reference
            handler_ref = None
            if handler_name in symbol_by_name:
                handler_ref = symbol_by_name[handler_name].id

            span = Span(
                start_line=current_call.start_point[0] + 1,
                end_line=current_call.end_point[0] + 1,
                start_col=current_call.start_point[1],
                end_col=current_call.end_point[1],
            )

            ctx = UsageContext.create(
                kind="call",
                context_name=f"route.{method_name}",  # e.g., "route.get", "route.post"
                position="args[last]",
                path=str(file_path),
                span=span,
                symbol_ref=handler_ref,
                metadata={
                    "route_path": route_path,
                    "http_method": method_name.upper(),
                    "handler_name": handler_name,
                },
            )
            contexts.append(ctx)

        current_call = next_call


def _get_enclosing_function(
    node: "tree_sitter.Node",
    source: bytes,
    local_symbols: dict[str, Symbol],
    span_index: SymbolsAt | None = None,
) -> Optional[Symbol]:
    """Walk up the tree to find the enclosing function.

    Uses a span-based index to avoid the short-name collision where
    ``symbol_by_name["compute"]`` is overwritten by whichever impl
    block is processed last, causing call edges to get the wrong
    ``src``.  Falls back to name-based lookup when no span index is
    provided (backward compatibility).

    Args:
        node: The current node.
        source: Source bytes for extracting text.
        local_symbols: Map of function names to Symbol objects.
        span_index: Optional ``(start_line, start_col) → Symbol`` index
            (:func:`symbols_at`): two functions on one line are two keys.

    Returns:
        The Symbol for the enclosing function, or None if not inside a function.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_item":
            # Prefer span-based lookup (immune to name collisions)
            if span_index is not None:
                sym = symbol_declared_by(current, span_index)
                if sym is not None:
                    return sym
            # Fallback: name-based lookup
            name_node = _find_child_by_field(current, "name")
            if name_node:
                func_name = node_text(name_node, source)
                # Try qualified name first (e.g., "Diff::compute")
                impl_target = _get_impl_target(current, source)
                if impl_target:  # pragma: no cover - defensive fallback
                    qualified = f"{impl_target}::{func_name}"
                    if qualified in local_symbols:
                        return local_symbols[qualified]
                if func_name in local_symbols:
                    return local_symbols[func_name]
        current = current.parent
    return None  # pragma: no cover - defensive


#: Use-tree node types that name an importable path.  ``crate`` / ``super``
#: appear here because a group item may be spelled with either.
_USE_NAME_NODE_TYPES = ("identifier", "scoped_identifier", "crate", "super")


def _join_use_path(prefix: str, segment: str) -> str:
    """Compose a use-path segment onto the prefix its enclosing groups built."""
    return f"{prefix}::{segment}" if prefix else segment


def _use_tree_bindings(
    node: "tree_sitter.Node",
    prefix: str,
    source: bytes,
    out: dict[str, str],
    wildcards: "list[str] | None" = None,
) -> None:
    """Record ``alias -> full path`` for one node of a Rust use-tree.

    ``prefix`` is the path the ENCLOSING groups have accumulated, without a
    trailing ``::``; it is empty at the top of a ``use_declaration``.  The
    walk is recursive because a use-tree nests -- ``use std::{fs::{File}};``
    is a group inside a group -- so the same six node shapes appear at every
    depth and the only thing that changes is the prefix.

    Wildcards are the one shape that deliberately yields no name: the set of
    names ``use a::*;`` brings into scope is a property of the imported
    module, which the analyzer cannot see, so registering anything in ``out``
    would invent a binding rather than record one.  This holds at the top
    level and inside a group, where a wildcard must not suppress its
    siblings. The wildcard's own path (``a``) goes into ``wildcards`` when the
    caller passes one: the file's import table records the module a wildcard
    opens (ADR-0064), and the linker, which knows every declaration, decides
    what a name then means.
    """
    kind = node.type

    if kind == "scoped_use_list":
        list_node = find_child_by_type(node, "use_list")
        if list_node is None:  # pragma: no cover - the grammar always pairs them
            return
        # The prefix is read TEXTUALLY, from the start of this node to the
        # opening brace, rather than by enumerating node types.  A use-path
        # prefix may be an ``identifier``, a ``scoped_identifier``, ``crate``,
        # ``self``, ``super``, a repeated ``super::super``, or carry a leading
        # ``::`` -- several node shapes spelling one concept, all of which the
        # source text already spells correctly.
        head = source[node.start_byte : list_node.start_byte].decode(
            "utf-8", errors="replace"
        )
        inner = _join_use_path(prefix, head.strip().rstrip(":"))
        for item in list_node.named_children:
            _use_tree_bindings(item, inner, source, out, wildcards)
        return

    if kind == "use_as_clause":
        # ``a::b as c`` and ``{self as c}``.  The renamed thing is the first
        # NAMED child; the new name is the last ``identifier``.
        named = node.named_children
        if not named:  # pragma: no cover - the grammar always fills the clause
            return
        path_node = named[0]
        alias_node = None
        for child in node.children:
            if child.type == "identifier":
                alias_node = child
        if alias_node is None:  # pragma: no cover - `as` always names a target
            return
        alias = node_text(alias_node, source)
        # ``use Trait as _;`` imports a trait ANONYMOUSLY -- there is no name
        # to call through, and ``_`` reaches this walk as an ordinary
        # identifier, so trusting the node type would bind the underscore.
        if not alias or alias == "_":
            return
        # A ``self`` here renames the MODULE, so the prefix IS the path;
        # composing it as a segment would build the nonexistent ``a::b::self``.
        full = prefix if path_node.type == "self" else _join_use_path(
            prefix, node_text(path_node, source)
        )
        if full:
            out[alias] = full
        return

    if kind == "self":
        # ``use a::b::{self, C};`` imports the module itself, under its own
        # last segment.  With no prefix (a bare ``use self;``) there is no
        # module to name.
        if prefix:
            out[prefix.rsplit("::", 1)[-1]] = prefix
        return

    if kind in _USE_NAME_NODE_TYPES:
        text = node_text(node, source)
        if text:
            full = _join_use_path(prefix, text)
            out[full.rsplit("::", 1)[-1]] = full
        return
    if kind == "use_wildcard" and wildcards is not None:
        written = node_text(node, source).rstrip("*").rstrip(":")
        opened = _join_use_path(prefix, written) if written else prefix
        if opened:
            wildcards.append(opened)
    # Anything else -- a wildcard, and the ``visibility_modifier`` that
    # ``pub use`` puts beside the use-tree -- binds no name.


#: Path roots that make a path ABSOLUTE by construction: the standard library
#: crates (plus a leading ``::``). Only these are split without a ``use`` alias
#: (INV-duzom). A bare ``Type::method`` is NOT: an unimported ``Command::new``
#: is a project type as often as not, and splitting it would put ``Command`` in
#: the module slot, which the component-suffix matcher pairs with
#: ``std::process::Command`` (INV-kipor's shape). A path through a third-party
#: crate (``serde_json::from_str``) would be absolute too, but telling a crate
#: from a local module needs the manifest, which this arm does not have.
_RUST_ABSOLUTE_PATH_ROOTS: frozenset[str] = frozenset({"std", "core", "alloc"})

#: ``a::b::c`` with plain identifier segments, optionally ``::``-rooted. A
#: turbofish (``Vec::<u8>::new``) or a qualified-self path
#: (``<T as Trait>::m``) does not match and is not split.
_PLAIN_RUST_PATH = re.compile(r"(?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+")


def _cargo_manifest(manifest: Path) -> "dict[str, Any]":
    """A ``Cargo.toml`` as a table. The file is one ``own_package_name``
    has just read a package name from, so it parses."""
    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python 3.10 fallback
        try:
            import tomli as tomllib
        except ImportError:
            return {}
    try:
        return tomllib.loads(manifest.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):  # pragma: no cover - parsed a moment ago
        return {}


#: Cargo's target kinds other than the library: the manifest's array key,
#: the directory it discovers that kind in, and the key that turns that
#: discovery off.
_CARGO_TARGET_KINDS = (
    ("bin", "src/bin", "autobins"),
    ("example", "examples", "autoexamples"),
    ("test", "tests", "autotests"),
    ("bench", "benches", "autobenches"),
)


class _InTreeCrates:
    """Where a ``use`` path that starts inside the tree lands (WI-rilof).

    Built once per run from the files the symbol pass saw. A package is a
    ``Cargo.toml`` with a ``[package] name`` (read by
    ``supply_chain.own_package_name``). Each of its Cargo TARGETS is a crate
    with a root file and a module tree (``_targets``): the library
    (``src/lib.rs``), the binaries (``src/main.rs``, ``src/bin/*.rs``), the
    examples, integration tests and benches (``examples/``, ``tests/``,
    ``benches/``: ``x.rs`` or ``x/main.rs``), ``build.rs``, and every
    ``[[bin]]`` / ``[[example]]`` / ``[[test]]`` / ``[[bench]]`` the manifest
    names. A root's modules are files in the standard layout below the
    root's directory (``a.rs`` or ``a/mod.rs``). A path's first segment
    selects where to start: ``crate`` (the root of this file's target),
    ``self`` / ``super`` (this file's module and its parents), or a crate
    name -- any in-tree package's library, ``-`` read as ``_``, which covers
    a workspace sibling and an integration test reaching its own library.
    Every other first segment (``std``, a registry crate) is outside the tree
    and gets None.

    The answer is the DEEPEST module file the path walks through: ``use
    crate_b::net::conn::Conn`` imports ``net/conn.rs``; a path whose next
    segment names an item or a module this layout cannot find stops at the
    last file reached, and at least at the crate root. A ``use`` inside
    inline ``mod x { }`` blocks passes their count as ``inline_depth``: a
    ``super`` first leaves those blocks (``#[cfg(test)] mod tests { use
    super::*; }`` names the file's own module), and a path that never leaves
    them names code in the current file. ``#[path]`` attributes are not read,
    and an inline module's children are items of its file, so a path through
    one stops at that file.

    TWO LAYOUTS. The import table and the calls read the targets
    (``by_target=True``, ``locate``'s default). The ``imports`` edges,
    function-value references and return-type lookups (``resolve``) read
    the package layout they were built on, in which every file of a package
    is in the library's module tree under ``src/``; their edges stay as they
    were.
    """

    def __init__(self, files: "dict[str, Path]") -> None:
        self._files = set(files)
        self._crate_dir_of: dict[str, Optional[Path]] = {}
        self.by_name: dict[str, Path] = {}
        manifests: dict[Path, Path] = {}
        for rel, abs_path in sorted(files.items()):
            crate_dir = self._find_crate_dir(Path(rel), abs_path, manifests)
            self._crate_dir_of[rel] = crate_dir
        # Each file's crate root, as ``(directory of the root, root file)``.
        # The file is None when two roots share the deepest directory above
        # the file (two integration tests that both declare ``mod common;``):
        # the module tree below that directory is known, the root is not.
        self._root_of: dict[str, tuple[Path, Optional[Path]]] = {}
        for package, manifest in manifests.items():
            self._assign_targets(
                [rel for rel, crate_dir in self._crate_dir_of.items() if crate_dir == package],
                self._targets(package, _cargo_manifest(manifest)), package,
            )
        # A tree analysed without its manifest (``reqwest/src``): files in no
        # package. When the analysis root holds ``lib.rs`` or ``main.rs`` it
        # is a crate's ``src/``: the library, the binary and ``bin/*.rs``
        # are the roots Cargo would find there, and the files their module
        # trees. Only the target layout reads this; the package layout, and
        # so the ``imports`` edges, place none of these files. Without either
        # file nothing is assumed.
        loose = sorted(rel for rel, crate_dir in self._crate_dir_of.items() if crate_dir is None)
        top = [Path(name) for name in ("lib.rs", "main.rs") if name in loose]
        if top:
            self._assign_targets(
                loose, top + [Path(rel) for rel in loose if Path(rel).parent == Path("bin")], None,
            )

    def _find_crate_dir(
        self, rel: Path, abs_path: Path, manifests: "dict[Path, Path]",
    ) -> Optional[Path]:
        from hypergumbo_core.supply_chain import own_package_name

        repo_root = abs_path.parents[len(rel.parts) - 1]
        for parent in rel.parents:
            manifest = repo_root / parent / "Cargo.toml"
            if not manifest.is_file():
                continue
            name = own_package_name(manifest)
            if name is None:
                continue  # a virtual workspace manifest: keep walking up
            self.by_name.setdefault(name.replace("-", "_"), parent)
            manifests.setdefault(parent, manifest)
            return parent
        return None

    def _targets(self, package: Path, manifest: "dict[str, Any]") -> "list[Path]":
        """The root files of ``package``'s targets that the run has, the
        library first: the ones the manifest names, and the ones Cargo
        discovers by itself unless the manifest turns that off."""
        roots: list[Path] = []

        def add(candidate: Path) -> None:
            if str(candidate) in self._files and candidate not in roots:
                roots.append(candidate)

        lib = manifest.get("lib")
        add(package / (lib.get("path") or "src/lib.rs") if isinstance(lib, dict)
            else package / "src/lib.rs")
        options = manifest.get("package")
        options = options if isinstance(options, dict) else {}
        if options.get("autobins", True) is not False:
            add(package / "src/main.rs")
        for kind, directory, auto in _CARGO_TARGET_KINDS:
            entries = manifest.get(kind)
            for entry in entries if isinstance(entries, list) else ():
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get("path"), str):
                    add(package / entry["path"])
                elif isinstance(entry.get("name"), str):
                    add(package / directory / f"{entry['name']}.rs")
                    add(package / directory / entry["name"] / "main.rs")
            if options.get(auto, True) is not False:
                for rel in sorted(self._files):
                    here = Path(rel)
                    if here.suffix == ".rs" and (
                        here.parent == package / directory
                        or (here.name == "main.rs" and here.parent.parent == package / directory)
                    ):
                        add(here)
        build = options.get("build", True)
        if isinstance(build, str):
            add(package / build)
        elif build is not False:
            add(package / "build.rs")
        return roots

    def _assign_targets(
        self, files: "list[str]", roots: "list[Path]", package: "Path | None",
    ) -> None:
        """Put every file of a package in the module tree of the root whose
        directory is the deepest one above it; the library (the first root)
        wins over a binary in the same directory (``src/``). A root in the
        package's own directory (``build.rs``) holds itself only: its
        directory is above every other file of the package."""
        for rel in files:
            here = Path(rel)
            if here in roots:
                self._root_of[rel] = (here.parent, here)
                continue
            above = [r for r in roots if r.parent != package and r.parent in here.parents]
            if not above:
                continue
            deepest = max(len(r.parent.parts) for r in above)
            sharing = [r for r in above if len(r.parent.parts) == deepest]
            root = sharing[0] if len(sharing) == 1 or sharing[0] == roots[0] else None
            self._root_of[rel] = (sharing[0].parent, root)

    def crate_dir(self, rel: str) -> Optional[Path]:
        """The directory of the in-tree crate ``rel`` belongs to, if any."""
        return self._crate_dir_of.get(rel)

    def _root_file(self, crate_dir: Path) -> Optional[Path]:
        for name in ("lib.rs", "main.rs"):
            candidate = crate_dir / "src" / name
            if str(candidate) in self._files:
                return candidate
        return None

    def _package_root(self, crate_dir: "Path | None") -> "tuple[Path, Optional[Path]] | None":
        """The package layout's crate root: ``src/`` and its lib.rs, else main.rs."""
        return (crate_dir / "src", self._root_file(crate_dir)) if crate_dir is not None else None

    def _own_root(self, rel: str, by_target: bool) -> "tuple[Path, Optional[Path]] | None":
        if by_target:
            return self._root_of.get(rel)
        return self._package_root(self._crate_dir_of.get(rel))

    def _children_dir(self, rel: str, root: "tuple[Path, Optional[Path]]") -> Path:
        """Where the modules a file declares live: beside a crate root, a
        ``mod.rs`` (and a ``lib.rs`` / ``main.rs``), else in the directory
        named after the file."""
        here = Path(rel)
        if here == root[1] or here.name in ("lib.rs", "main.rs", "mod.rs"):
            return here.parent
        return here.parent / here.stem

    def _module_file(
        self, module_dir: Path, root: "tuple[Path, Optional[Path]]",
    ) -> Optional[Path]:
        """The file that declares the module whose children live in ``module_dir``."""
        if module_dir == root[0]:
            return root[1]
        for candidate in (module_dir / "mod.rs", module_dir.with_suffix(".rs")):
            if str(candidate) in self._files:
                return candidate
        return None

    def resolve(
        self, rel: str, import_path: str, inline_depth: int = 0,
    ) -> Optional[str]:
        """The repo-relative file ``import_path`` imports from ``rel``, or
        None, in the PACKAGE layout (the class docstring).

        ``rel`` itself is returned for a path that stays in the current file
        (``self::`` / ``super::`` inside an inline module)."""
        located = self.locate(rel, import_path, inline_depth, by_target=False)
        return located[0] if located is not None else None

    def locate(
        self, rel: str, import_path: str, inline_depth: int = 0, by_target: bool = True,
    ) -> "tuple[str, list[str], int] | None":
        """Where ``import_path`` lands from ``rel``: the file (``resolve``),
        the segments left after the module files the path walked through
        (the item, ``Type::f``, an inline module's path), and how many of the
        ``inline_depth`` enclosing inline modules those segments are relative
        to (0: the file's root). ``use crate::db::Conn`` from anywhere is
        ``("src/db.rs", ["Conn"], 0)``; ``super::f`` written two inline
        modules deep is ``(rel, ["f"], 1)``. None as for ``resolve``."""
        segments = [s for s in import_path.split("::") if s and s != "*"]
        if not segments:
            return None
        own = self._own_root(rel, by_target)
        head = segments[0]
        if head == "crate" and own is not None:
            root, rest = own, segments[1:]
            module_dir = root[0]
        elif head in ("self", "super") and own is not None:
            root = own
            module_dir = self._children_dir(rel, root)
            rest = segments
            if rest[0] == "self":
                rest = rest[1:]
            while rest and rest[0] == "super" and inline_depth > 0:
                inline_depth, rest = inline_depth - 1, rest[1:]
            if inline_depth > 0:
                # Still inside this file's inline modules.
                return rel, rest, inline_depth
            while rest and rest[0] == "super":
                if module_dir == root[0]:
                    return None  # above the crate root
                module_dir, rest = module_dir.parent, rest[1:]
        elif head in self.by_name:
            root = self._package_root(self.by_name[head])  # type: ignore[assignment]
            rest, module_dir = segments[1:], root[0]
        elif own is not None and inline_depth == 0:
            # ``use util::helper;`` beside ``mod util;``: since the 2018
            # edition a path may start at a child module of the module it is
            # written in. Positive evidence only -- the child module has a
            # file -- so ``use serde::Serialize`` still resolves to nothing
            # (INV-hupis).
            root, rest = own, segments
            module_dir = self._children_dir(rel, root)
            if self._module_file(module_dir / head, root) is None:
                return None
        else:
            return None
        best = self._module_file(module_dir, root)
        if best is None and not by_target:
            return None  # the package layout stops at a crate with no root file
        return self._walk(best, module_dir, root, rest)

    def _walk(
        self, best: Optional[Path], module_dir: Path,
        root: "tuple[Path, Optional[Path]]", rest: list[str],
    ) -> "tuple[str, list[str], int] | None":
        """From the module file ``best`` (children in ``module_dir``), down
        through the module files ``rest`` names, as far as they go. None when
        that ends at a crate root that is not known (``_root_of``)."""
        walked = 0
        for segment in rest:
            nxt = self._module_file(module_dir / segment, root)
            if nxt is None:
                break
            best, module_dir, walked = nxt, module_dir / segment, walked + 1
        return (str(best), rest[walked:], 0) if best is not None else None

    def descend(self, module_file: str, segments: list[str]) -> "tuple[str, list[str]] | None":
        """Where ``segments`` lead from the module FILE ``module_file`` (a
        namespace binding's file: ``use crate::db;`` then ``db::pool::take``
        walks ``pool`` from ``db.rs``): the deepest module file reached and
        the segments left, as ``locate`` answers. None for a file in no crate."""
        root = self._root_of.get(module_file)
        if root is None:
            return None
        located = self._walk(
            Path(module_file), self._children_dir(module_file, root), root, segments,
        )
        return (located[0], located[1]) if located is not None else None


def _inline_mod_depth(node: "tree_sitter.Node") -> int:
    """How many inline ``mod x { ... }`` blocks enclose ``node``."""
    depth = 0
    parent = node.parent
    while parent is not None:
        if parent.type == "mod_item":
            depth += 1
        parent = parent.parent
    return depth


def _extract_use_aliases(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract use-statement aliases from a parsed Rust tree.

    Maps each imported name to the full path it names, so a later call
    through that name can be split into a module slot and a member slot:

    - ``use crate::module::func;``        -> ``func: crate::module::func``
    - ``use std::io::Write;``             -> ``Write: std::io::Write``
    - ``use foo::bar as baz;``            -> ``baz: foo::bar``
    - ``use std::fs::{File, read};``      -> ``File: std::fs::File``,
      ``read: std::fs::read``

    The last form is why this is a recursive walk rather than direct-child
    lookups.  Every non-grouped form is a DIRECT child of
    ``use_declaration``, but a grouped list is wrapped in a
    ``scoped_use_list`` one level down, which a direct-child lookup misses.
    A call through a missed import reaches no module slot and matches no
    ``io_primitives`` row -- silently, because the file still parses and the
    call edge is still emitted (INV-zuvib).

    Only a ``use`` at module scope is read: one in a block binds its names in
    that block alone (:func:`_rust_scoped_use_aliases`).

    Returns a dict mapping local alias -> full import path.
    """
    aliases: dict[str, str] = {}
    for node in iter_tree(tree.root_node):
        if node.type != "use_declaration" or _rust_in_block(node):
            continue
        for child in node.named_children:
            _use_tree_bindings(child, "", source, aliases)
    return aliases


def _rust_in_block(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` sits in a block (a function body, a nested block)
    rather than at the scope of a module."""
    parent = node.parent
    while parent is not None:
        if parent.type == "block":
            return True
        if parent.type == "mod_item":
            return False
        parent = parent.parent
    return False


def _rust_scoped_use_aliases(
    tree: "tree_sitter.Tree", source: bytes, module_aliases: dict[str, str],
) -> ScopedVarTypes:
    """The ``use`` aliases each node sees: the module's, and those of every
    block around it, the innermost winning.

    A ``use`` declared in a block is an item of that block: its names are bound
    in the block and nowhere else, so two functions that each write ``use
    a::X as S;`` and ``use b::Y as S;`` mean two different things by ``S``. One
    table per file made the later declaration in the file name both (ripgrep's
    ``flags/defs.rs``). The table is a :class:`ScopedVarTypes`, whose bindings
    close with their scope: a block that declares a ``use`` opens one, and
    :meth:`ScopedVarTypes.at` answers for a node after the walk. The module's
    aliases are bound outside every scope, so their order in the file does not
    matter, as it does not in Rust. A block sees the ``use`` items its
    enclosing blocks declare before it in the file; one declared after a
    nested block is not seen inside that nested block.
    """
    aliases = ScopedVarTypes(remember=True)
    for name, path in module_aliases.items():
        aliases.bind_outer(name, path)
    for node in iter_tree(tree.root_node):
        aliases.close_scopes_before(node)
        if node.type == "block" and any(
            child.type == "use_declaration" for child in node.named_children
        ):
            aliases.open_scope(node)
        elif node.type == "use_declaration" and _rust_in_block(node):
            names: dict[str, str] = {}
            for child in node.named_children:
                _use_tree_bindings(child, "", source, names)
            for name, path in names.items():
                aliases[name] = path
    return aliases


def _aliases_at(
    aliases: "dict[str, str]", node: "tree_sitter.Node",
) -> "dict[str, str]":
    """The aliases ``node`` sees: a :class:`ScopedVarTypes` answers per node,
    a plain dict is one table for the whole file."""
    return aliases.at(node) if isinstance(aliases, ScopedVarTypes) else aliases


#: What a binding of ``_rust_use_bindings`` is: a name a ``use`` binds, a
#: module a ``use ...::*`` opens, or a child module a ``mod m;`` declares.
_USE_NAME, _USE_WILDCARD, _MOD_DECLARED = "use", "wildcard", "mod"


def _rust_use_bindings(
    root: "tree_sitter.Node", source: bytes,
) -> "Iterator[tuple[str, str, str, tuple[str, ...]]]":
    """Every binding a file's ``use`` declarations and bodyless ``mod m;``
    items make, as ``(kind, local name, path as written, inline modules)``.

    The use-tree walk is ``_use_tree_bindings``, the one the alias map uses,
    with the wildcards kept. A top-level ``use { a::b, c };`` is walked item
    by item, as the imports edges walk it. The inline modules are the ``mod
    x { }`` blocks around the declaration, outermost first: ``super`` leaves
    them first (``_InTreeCrates.locate``). ``mod m;`` binds ``m`` to the
    child module's file, written ``self::m``. ``extern crate`` is not read.
    A ``use`` in a block is not a binding of the file: it holds in its block
    only (:func:`_rust_scoped_use_aliases`), and this table has one meaning
    per name.
    """
    for node in iter_tree(root):
        if node.type == "use_declaration" and not _rust_in_block(node):
            names: dict[str, str] = {}
            wildcards: list[str] = []
            for child in node.named_children:
                items = child.named_children if child.type == "use_list" else [child]
                for item in items:
                    _use_tree_bindings(item, "", source, names, wildcards)
            mods = tuple(_get_rust_mod_path(node, source))
            for local, path in names.items():
                yield _USE_NAME, local, path, mods
            for path in wildcards:
                yield _USE_WILDCARD, "", path, mods
        elif node.type == "mod_item" and node.child_by_field_name("body") is None:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = node_text(name_node, source)
                yield _MOD_DECLARED, name, f"self::{name}", tuple(_get_rust_mod_path(node, source))


def _rust_passed_on_from_a_library(
    file: str,
    name: str,
    crates: "_InTreeCrates",
    bindings_of: "Callable[[str], list[tuple[str, str, str, tuple[str, ...]]]]",
    declares: "Callable[[str, str], bool]",
) -> bool:
    """Whether ``name``, imported from ``file``, is a library's: the file
    does not declare it but binds it with a ``use`` of a path outside the
    tree (lib.rs's ``pub use url::Url;``), directly or through further
    ``use`` declarations of the tree (each followed to the file it reaches,
    as ``_rust_import_scope`` follows its own). A name the file declares
    (also when a ``#[cfg]`` alternative of it is a library's), or gets
    through a wildcard, is not a library's here.
    """
    for _ in range(8):  # a longer chain of re-exports is not code a person wrote
        if declares(file, name):
            return False
        passing_on = [
            (path, mods) for kind, local, path, mods in bindings_of(file)
            if kind == _USE_NAME and local == name
        ]
        if len(passing_on) != 1:
            return False
        path, mods = passing_on[0]
        located = crates.locate(file, path, len(mods))
        if located is None:
            head = path.lstrip(":").split("::", 1)[0]
            return head not in ("crate", "self", "super") and head not in crates.by_name
        file, rest, _ = located
        if not rest:
            return False
        name = rest[-1]
    return False


def _rust_import_scope(
    bindings: "list[tuple[str, str, str, tuple[str, ...]]]",
    rel: str,
    crates: "_InTreeCrates",
    bindings_of: "Callable[[str], list[tuple[str, str, str, tuple[str, ...]]]]",
    declares: "Callable[[str, str], bool]",
) -> ImportScope:
    """What a file's imports bind, as the table the shared call-resolution
    pass reads (ADR-0064, piece b): its modules are repo-relative FILES.

    A path is turned into a file by the analyzer's own crate layout
    (``_InTreeCrates.locate``), the same resolver as the ``imports`` edges:

    * a path that ends at a module file is a NAMESPACE binding (``use
      crate::db;``, ``use crate::db::{self}``, ``use crate::db as d;``,
      ``mod db;``): ``db::connect()`` is the function ``connect`` of that
      file;
    * a path that goes on past its last module file names an ITEM of that
      file, an EXPLICIT binding of the item's name (``use crate::db::Conn
      as C;``: ``C`` is ``Conn`` of ``db.rs``). An item in an inline module
      of the file (``use crate::db::inner::f``) is bound to the file and
      its own name: the table is per file;
    * a wildcard that ends at a module file opens that file (``use
      crate::db::*;``); one that ends past it opens an enum or a type
      (``use self::Kind::*;``) and is not recorded.

    Not recorded: a path the layout does not reach (a library: ``std``, a
    registry crate; or a module the layout cannot find, which includes
    every path of a tree analysed without its ``Cargo.toml``); ``mod m;``
    inside an inline module; a local name two declarations of the file bind
    to two different things (``mod a { use x::f; } mod b { use y::f; }``:
    the table is per file, and a guess between them is not made). A binding
    to a file that only re-exports the name (``pub use``) is recorded as
    written: the lookup finds no declaration there, and follows it. One
    that the named file passes on from a LIBRARY (``use crate::Url;`` where
    lib.rs has ``pub use url::Url;``: ``_rust_passed_on_from_a_library``,
    which reads that file's ``use`` declarations, ``bindings_of``, and its
    declarations, ``declares``) is a library's name and is not recorded.
    """
    # Library names are screened: no stub is made for a
    # SUPPRESSED_METHOD_NAMES name on an untyped receiver.
    scope = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
    bound: dict[str, tuple[str, str]] = {}
    conflicted: set[str] = set()
    for kind, local, path, mods in bindings:
        located = crates.locate(rel, path, len(mods))
        if located is None:
            continue
        file, rest, _ = located
        if kind == _USE_WILDCARD:
            if not rest:
                scope.add_open_wildcard(file)
            continue
        if kind == _MOD_DECLARED and (rest or file == rel):
            continue
        binding = (file, rest[-1] if rest else "")
        if bound.setdefault(local, binding) != binding:
            conflicted.add(local)
    for local, (file, name) in bound.items():
        if local in conflicted or (
            name and _rust_passed_on_from_a_library(file, name, crates, bindings_of, declares)
        ):
            continue
        if name:
            scope.add_named(file, name, alias=local)
        else:
            scope.add_namespace(file, local)
    return scope


#: The kinds a path call can name: a function, a method or associated
#: function, a tuple struct (``crate::m::Wrapper(x)``), an enum variant.
_RUST_PATH_CALLABLE_KINDS = frozenset({"function", "method", "struct", "field"})


def _rust_declares_inline_module(
    node: "tree_sitter.Node", name: str, source: bytes,
) -> bool:
    """Whether the module ``node`` is written in declares ``mod name { }``:
    a direct item of the enclosing ``mod`` block, or of the file when there
    is none. A bodyless ``mod name;`` is a file module, which the import
    table binds (``_rust_use_bindings``)."""
    holder = node.parent
    while holder is not None and holder.type != "mod_item":
        if holder.parent is None:
            break
        holder = holder.parent
    if holder is None:
        return False  # pragma: no cover - a call node always has a parent
    body = holder.child_by_field_name("body") if holder.type == "mod_item" else holder
    if body is None:
        return False  # pragma: no cover - code is never written inside ``mod name;``
    for item in body.named_children:
        if item.type != "mod_item" or item.child_by_field_name("body") is None:
            continue
        name_node = item.child_by_field_name("name")
        if name_node is not None and node_text(name_node, source) == name:
            return True
    # A declaration under ``name::...`` with no ``mod name { }`` here would be
    # a type's member, and a path through a type of the file is settled
    # before this is asked (``local_symbols``): the check states the evidence
    # the bind rests on, and holds if that order ever changes.
    return False  # pragma: no cover - see the comment above


def _rust_inline_module_item(
    path: str,
    rel: str,
    mod_path: list[str],
    scope: ImportScope,
    decls_by_path: "dict[tuple[str, str], list[Symbol]]",
    node: "tree_sitter.Node",
    source: bytes,
    bound_here: "AbstractSet[str]",
) -> "Symbol | None":
    """The item a path names when it STARTS AT AN INLINE MODULE of the module
    it is written in: ``convert::f()`` beside ``mod convert { pub fn f() {} }``.

    An inline module is in scope by its declaration, with no ``use``, so the
    import table holds no binding for the shared pass to read, and the path
    is the same item ``self::convert::f()`` names. Read only on Rust's own
    evidence (ADR-0064): the file declares exactly one callable item under
    the caller's module path plus the path as written, the head IS a ``mod
    name { }`` of the caller's own module (not a type, and not a module
    declared one level out or in), and no ``use`` binds the head where the
    call is written (``bound_here``: the module's ``use`` names and those of
    the blocks around the call; a ``use`` in a block wins there over the
    module's item of the same name). One declaration, or ``None``.
    """
    segments = path.split("::")
    head = segments[0]
    if (
        head in bound_here
        or scope.named(head) is not None
        or scope.namespace(head) is not None
    ):
        return None
    found = [
        s for s in decls_by_path.get((rel, "::".join([*mod_path, *segments])), ())
        if s.kind in _RUST_PATH_CALLABLE_KINDS
    ]
    if len(found) != 1 or not _rust_declares_inline_module(node, head, source):
        return None
    return found[0]


def _rust_path_target(
    path: str,
    rel: str,
    mod_path: list[str],
    scope: ImportScope,
    decls_by_path: "dict[tuple[str, str], list[Symbol]]",
    crates: "_InTreeCrates | None",
    node: "tree_sitter.Node",
    source: bytes,
    bound_here: "AbstractSet[str]",
) -> "Symbol | None":
    """The item a path call names when the path is ROOTED where the module
    layout reads it: ``crate::db::connect()``, ``self::helper()``,
    ``super::Conn::new()``, ``other_crate::f()`` (an in-tree crate the file
    does not bind to something else). The layout gives the file and the
    segments left (``_InTreeCrates.locate``); the item is the declaration of
    that file whose qualified name they spell, inline modules included
    (``super::f`` two inline modules deep is ``outer::f``). One declaration,
    or ``None``. A path that starts at an inline module of the module it is
    written in is read first, with no layout needed
    (``_rust_inline_module_item``). A path whose head is a ``use`` or
    ``mod m;`` binding is not looked at here: the import table is the shared
    pass's to read."""
    inline = _rust_inline_module_item(
        path, rel, mod_path, scope, decls_by_path, node, source, bound_here)
    if inline is not None:
        return inline
    if crates is None:
        return None
    head = path.split("::", 1)[0]
    rooted = head in ("crate", "self", "super") or (
        head in crates.by_name
        and scope.named(head) is None and scope.namespace(head) is None
    )
    located = crates.locate(rel, path, len(mod_path)) if rooted else None
    if located is None or not located[1]:
        return None
    file, rest, levels = located
    found = [
        s for s in decls_by_path.get((file, "::".join([*mod_path[:levels], *rest])), ())
        if s.kind in _RUST_PATH_CALLABLE_KINDS
    ]
    return found[0] if len(found) == 1 else None


def _rust_constructed_type(
    target: Symbol,
    decls_by_path: "dict[tuple[str, str], list[Symbol]]",
) -> "Symbol | None":
    """The type a construction naming ``target`` builds, or ``None``.

    A struct builds itself (``Point { .. }``, the tuple struct ``Wrapper(x)``);
    an enum variant (a ``field`` symbol ``Enum::Variant``, declared in the
    enum's body) builds its enum (``Shape::Circle { r }``, ``Shape::Square(2)``).
    A struct's named field, a function or a method builds nothing: a call onto
    one stays a ``calls`` edge.
    """
    if target.kind == "struct":
        return target
    if target.kind != "field" or not target.qualified_name:
        return None
    owner = target.qualified_name.rpartition("::")[0]
    enums = [s for s in decls_by_path.get((target.path, owner), ()) if s.kind == "enum"]
    return enums[0] if len(enums) == 1 else None


def _rust_call_or_construction(
    caller: Symbol,
    target: Symbol,
    line: int,
    by: str,
    run_id: str,
    decls_by_path: "dict[tuple[str, str], list[Symbol]]",
    call_meta: "dict[str, object] | None",
    construct_meta: "dict[str, object] | None",
) -> list[Edge]:
    """The edges of a call bound to ``target``: ``calls``, or, when the call
    names a type (the tuple struct ``Wrapper(x)``, the variant
    ``Shape::Square(2)``), ``instantiates`` onto the struct or enum it builds
    (``_rust_constructed_type``), and for a variant the reference onto it
    (``_rust_variant_reference``). A call whose callee is a type is a
    construction, and the construction hop reads ``instantiates`` onto a type.
    """
    built = _rust_constructed_type(target, decls_by_path)
    if built is not None:
        return [Edge.create(
            src=caller.id, dst=built.id, edge_type="instantiates", line=line,
            evidence_type="ast_call", origin=PASS_ID, origin_run_id=run_id,
            meta=construct_meta, resolved_by=by,
        ), *_rust_variant_reference(caller, target, built, line, run_id)]
    return [Edge.create(
        src=caller.id, dst=target.id, edge_type="calls", line=line,
        evidence_type="ast_call", origin=PASS_ID, origin_run_id=run_id,
        meta=call_meta, resolved_by=by,
    )]


def _rust_variant_reference(
    caller: Symbol, target: Symbol, built: Symbol, line: int, run_id: str,
) -> list[Edge]:
    """The ``references`` edge onto the variant a construction names, beside
    its ``instantiates`` onto the enum: ``Shape::Square(2)`` and
    ``Shape::Circle { r }`` use the variant ``Shape::Square`` /
    ``Shape::Circle`` (a ``field`` symbol), which the edge onto the enum
    alone does not say. A name reference (evidence ``ast_ref``); no
    ``resolved_by``, which marks the call family only. None for a struct,
    which builds itself.
    """
    if built is target:
        return []
    return [Edge.create(
        src=caller.id, dst=target.id, edge_type="references", line=line,
        evidence_type="ast_ref", origin=PASS_ID, origin_run_id=run_id,
    )]


def _rust_struct_expression_target(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    local_symbols: dict[str, Symbol],
    items_by_qname: dict[str, Symbol],
    in_file_globs: "dict[tuple[str, ...], list[tuple[str, ...]]]",
    import_scope: ImportScope,
    decls_by_path: "dict[tuple[str, str], list[Symbol]]",
    crates: "_InTreeCrates | None",
    bound_here: "AbstractSet[str]",
) -> "tuple[Symbol | None, str, str]":
    """What a struct expression ``T { .. }`` names: ``(symbol, mark, path)``.

    The name is read exactly as a call in the same position is: ``Self`` is
    the enclosing impl's type (``own_type``); a bare name is the item of the
    expression's own module (``same_module``, or ``import`` through a
    wildcard of this file); a path is the item this file declares under it,
    or the one a path rooted at ``crate`` / ``self`` / ``super`` / an
    in-tree crate reaches (``qualified``). The symbol is the one the name
    settles on (the struct, or the variant ``field``, whose enum the caller
    reads with ``_rust_constructed_type``), or ``None`` when that does not
    settle it; ``path``, when nothing settles, is the name as written (``Self`` replaced by
    the impl's type), for the caller to report. A name the import table
    binds is the shared pass's to look up, as it is for a call (ADR-0064).
    """
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return None, "", ""  # pragma: no cover - a struct expression always names its type
    if name_node.type == "generic_type_with_turbofish":
        # ``Gen::<u8> { .. }``: the type is the part before the arguments.
        name_node = name_node.child_by_field_name("type") or name_node
    path = node_text(name_node, source)
    by = resolved_by.QUALIFIED
    if path == "Self" or path.startswith("Self::"):
        impl_type = _get_impl_target(node, source)
        if impl_type is None:
            # ``Self { .. }`` outside an impl (a trait's default body) does
            # not compile: ``Self`` is not known to be a struct there.
            return None, "", ""  # pragma: no cover - not valid Rust
        path = impl_type + path[len("Self"):]
        by = resolved_by.OWN_TYPE
    target: "Symbol | None" = None
    if "::" not in path:
        own = _rust_own_module_item(path, node, source, items_by_qname, in_file_globs)
        if own is not None:
            target, by = own[0], (by if by == resolved_by.OWN_TYPE else own[1])
    else:
        target = local_symbols.get(path) or _rust_path_target(
            path, file_path, _get_rust_mod_path(node, source),
            import_scope, decls_by_path, crates, node, source, bound_here,
        )
    return target, by, (path if target is None else "")


def _rust_path_module(
    path: str,
    rel: str,
    mod_path: list[str],
    scope: ImportScope,
    crates: "_InTreeCrates",
) -> "tuple[str, list[str]] | None":
    """The module FILE a path written in ``rel`` walks to, and the segments
    left after it: ``crate::db::Conn::new`` is ``("src/db.rs", ["Conn",
    "new"])``. A path starts at a namespace binding of the file (``use
    crate::db;`` or ``mod db;``, walked on from that file:
    ``db::pool::take``), or is rooted where the layout reads it (``crate`` /
    ``self`` / ``super`` / an in-tree crate the file does not bind to
    something else). None otherwise: a library, an explicit binding (a type
    or item the table names, which the shared pass reads by itself), a path
    that stays in this file's inline modules."""
    head, _, tail = path.partition("::")
    bound = scope.namespace(head)
    if bound is not None:
        return crates.descend(bound, tail.split("::")) if tail else None
    if scope.named(head) is not None or not (
        head in ("crate", "self", "super") or head in crates.by_name
    ):
        return None
    located = crates.locate(rel, path, len(mod_path))
    if located is None or located[2]:
        return None
    return located[0], located[1]


def _rust_owner_namespace(
    path: str,
    items: int,
    rel: str,
    mod_path: list[str],
    scope: ImportScope,
    crates: "_InTreeCrates | None",
) -> "tuple[str, str] | None":
    """The namespace record that lets the shared pass read a path it could
    not otherwise follow: ``(dotted path, module file)`` when ``path`` walks
    to a module file (``_rust_path_module``) and what is left after that file
    is one item, or, with ``items=2``, a type and its member. ``crate::f``
    (re-exported by lib.rs) gives ``("crate", "src/lib.rs")``: the linker asks
    the binding ``crate`` for ``f`` and follows the ``pub use``.
    ``crate::pg::Conn::new`` gives ``("crate.pg", "src/pg.rs")``, which is
    also what a receiver typed ``crate::pg::Conn`` needs (``items=1``)."""
    if crates is None:
        return None
    reached = _rust_path_module(path, rel, mod_path, scope, crates)
    if reached is None or not 1 <= len(reached[1]) <= items:
        return None
    owner = path.split("::")[: -len(reached[1])]
    return ".".join(owner), reached[0]


def _rust_in_file_globs(
    bindings: "list[tuple[str, str, str, tuple[str, ...]]]",
    rel: str,
    crates: "_InTreeCrates",
) -> "dict[tuple[str, ...], list[tuple[str, ...]]]":
    """The wildcard imports of a file that open a module OF THIS FILE: for
    each inline module path (``()`` the file's root), the module paths its
    ``use ...::*;`` declarations open. ``#[cfg(test)] mod tests { use
    super::*; }`` opens the root from ``("tests",)``; ``use self::jsonb::*;``
    at the root opens ``("jsonb",)``. The import table is per file and
    cannot say this; the analyzer follows it itself (``_rust_own_module_item``)."""
    opened: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for kind, _, path, mods in bindings:
        if kind != _USE_WILDCARD:
            continue
        located = crates.locate(rel, path, len(mods))
        if located is not None and located[0] == rel:
            _, rest, levels = located
            opened.setdefault(mods, []).append((*mods[:levels], *rest))
    return opened


def _rust_own_module_item(
    name: str,
    node: "tree_sitter.Node",
    source: bytes,
    items_by_qname: dict[str, Symbol],
    in_file_globs: "dict[tuple[str, ...], list[tuple[str, ...]]]",
) -> "tuple[Symbol, str] | None":
    """The item a bare name means in the module the call is written in, and
    the mark: the file's free function (or tuple struct) whose qualified name
    is the call's inline ``mod`` path plus ``name`` (``same_module``). A
    module's items are visible in it without an import; another module's,
    the same file's included, only through one (INV-lopus). The imports
    followed here are the wildcards that open a module of this same file
    (``_rust_in_file_globs``; ``use super::*;`` in every ``#[cfg(test)] mod
    tests``), transitively, as Rust's glob imports are; one item found
    through them is ``import``, two different ones are a tie and ``None``."""
    start = tuple(_get_rust_mod_path(node, source))
    found = items_by_qname.get(_make_rust_qualified_name(list(start), None, name))
    if found is not None:
        return found, resolved_by.SAME_MODULE
    seen, todo, hits = {start}, list(in_file_globs.get(start, ())), set()
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        item = items_by_qname.get(_make_rust_qualified_name(list(module), None, name))
        if item is not None:
            hits.add(item.id)
            found = item
        else:
            todo.extend(in_file_globs.get(module, ()))
    return (found, resolved_by.IMPORT) if found is not None and len(hits) == 1 else None


def _extract_macro_call_names(
    token_tree_node: "tree_sitter.Node",
    source: bytes,
) -> list[tuple[str, int]]:
    """Extract call-like patterns from a macro's token_tree.

    Tree-sitter parses macro bodies (tokio::select!, println!, etc.) as flat
    token sequences, not structured AST.  This function pattern-matches
    token sequences to identify likely function/method calls.

    Returns (callee_name, line) pairs.  ``callee_name`` may be qualified
    (``Foo::bar``) or simple (``bar``).
    """
    results: list[tuple[str, int]] = []
    children = token_tree_node.children
    i = 0
    while i < len(children):
        child = children[i]
        # Pattern: identifier ( ... ) — simple call
        # Pattern: identifier :: identifier ( ... ) — scoped call
        # Pattern: self . identifier ( ... ) — method call
        if child.type == "identifier":
            text = node_text(child, source)
            line = child.start_point[0] + 1
            # Look ahead for :: or (
            if i + 1 < len(children):
                nxt = children[i + 1]
                if nxt.type == "::" and i + 3 < len(children):
                    # scoped: Foo::bar(...) or Self::bar(...)
                    name_node = children[i + 2]
                    paren = children[i + 3] if i + 3 < len(children) else None
                    if (
                        name_node.type == "identifier"
                        and paren is not None
                        and paren.type == "token_tree"
                    ):
                        scope = text
                        name = node_text(name_node, source)
                        results.append((f"{scope}::{name}", line))
                        i += 4
                        continue
                elif nxt.type == "token_tree":
                    # simple call: foo(...)
                    results.append((text, line))
                    i += 2
                    continue
        # Handle lowercase self: self.method(...) or self::method(...)
        # Tree-sitter gives lowercase self node type "self", not "identifier"
        elif child.type == "self" and i + 3 < len(children):
            line = child.start_point[0] + 1
            nxt = children[i + 1]
            if nxt.type == ".":
                # self.method(...)
                meth = children[i + 2]
                paren = children[i + 3]
                if meth.type == "identifier" and paren.type == "token_tree":
                    results.append((node_text(meth, source), line))
                    i += 4
                    continue
            # Note: self::foo() means module-relative path, not a method call.
            # It would be handled as a scoped_identifier if tree-sitter
            # parsed it, but inside token_tree it's ambiguous. Skip it.
        # Recurse into nested token_tree (e.g., branches of select!)
        if child.type == "token_tree":
            results.extend(_extract_macro_call_names(child, source))
        i += 1
    return results


#: Where an expression is a VALUE, by parent node type and, when the parent
#: has other expression children too, the field that holds the value
#: (META-mino). ``None``: every named child is a value position.
_RUST_VALUE_PARENTS: dict[str, str | None] = {
    "field_initializer": "value",
    "let_declaration": "value",
    "static_item": "value",
    "const_item": "value",
    "assignment_expression": "right",
    "array_expression": None,
    "tuple_expression": None,
    "arguments": None,
    # A block's tail expression is its value (a statement is wrapped in
    # ``expression_statement``), and so is a ``return``'s operand.
    "block": None,
    "return_expression": None,
}

#: What a ``Type`` in a ``Type::f`` value path may be declared as; also what
#: declares a type a receiver can have.
_RUST_TYPE_KINDS: frozenset[str] = frozenset({
    "struct", "enum", "trait", "type_alias",
})

#: Pattern-holding nodes and the field their pattern is in; every identifier
#: under that pattern is a local binding.
_RUST_PATTERN_FIELDS: dict[str, str] = {
    "let_declaration": "pattern",
    "parameter": "pattern",
    "match_arm": "pattern",
    "for_expression": "pattern",
    "let_condition": "pattern",
}


def _is_rust_value_position(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` is an expression whose value is used, not called,
    named or matched (META-mino)."""
    parent = node.parent
    if parent is None or parent.type not in _RUST_VALUE_PARENTS:
        return False
    field = _RUST_VALUE_PARENTS[parent.type]
    if field is None:
        return True
    value = parent.child_by_field_name(field)
    return value is not None and value.id == node.id


def _rust_locally_bound(node: "tree_sitter.Node", name: str, source: bytes) -> bool:
    """Whether ``name`` is bound by a pattern, parameter or closure parameter
    in a function that encloses ``node`` -- a local value, not the item."""
    current = node.parent
    while current is not None:
        if current.type in ("function_item", "closure_expression"):
            for sub in iter_tree(current):
                if sub.type == "closure_parameters":
                    patterns = [sub]
                else:
                    field = _RUST_PATTERN_FIELDS.get(sub.type)
                    held = sub.child_by_field_name(field) if field else None
                    patterns = [held] if held is not None else []
                for bound_pattern in patterns:
                    for ident in iter_tree(bound_pattern):
                        if ident.type == "identifier" and node_text(ident, source) == name:
                            return True
        current = current.parent
    return False


def _rust_value_target(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
    local_symbols: dict[str, Symbol],
    free_fns_by_qname: dict[str, Symbol],
    use_aliases: dict[str, str],
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
) -> tuple[Symbol, float | None] | None:
    """The function a value-position path names, scored, or ``None``.

    A BARE name is scoped as Rust scopes it: a function this file declares
    (its own module's, by qualified name, before any same-named one), else one
    a ``use`` imports -- never a same-named function elsewhere that nothing
    imports. A locally bound name is the local. A PATH resolves by its text:
    ``Self::f`` / ``Type::f`` as the qualified method or function, and a
    module path (``crate::b::handler``) -- like an imported name, whose
    ``use`` path is one -- by :func:`_rust_function_in_module`.
    """
    text = node_text(node, source)
    if node.type == "identifier":
        if _rust_locally_bound(node, text, source):
            return None
        local = local_symbols.get(text)
        if local is not None and local.kind == "function":
            return free_fns_by_qname.get(
                _make_rust_qualified_name(_get_rust_mod_path(node, source), None, text),
            ) or local, None
        if text not in use_aliases:
            return None
        return _rust_function_in_module(
            use_aliases[text], file_path, candidates_by_name, crates,
        )
    if text.startswith("Self::"):
        impl_type = _get_impl_target(node, source)
        if impl_type is None:
            return None
        text = f"{impl_type}::{text[len('Self::'):]}"
    owner = text.rpartition("::")[0].rsplit("::", 1)[-1]
    if owner in ("crate", "self", "super") or owner[:1].islower():
        return _rust_function_in_module(
            text, file_path, candidates_by_name, crates,
        )
    # ``Type::f`` with a ``Type`` this repo does not declare (``String::from``,
    # ``log::LevelFilter::from``) is chosen by trait dispatch on the argument
    # type, which this pass cannot see: a repo ``impl From<Foo> for String``
    # would otherwise bind every ``.map(String::from)`` on a ``&str``.
    owners = candidates_by_name.get(owner) or [
        s for s in local_symbols.values() if s.name == owner
    ]
    if not any(s.kind in _RUST_TYPE_KINDS for s in owners):
        return None
    local = local_symbols.get(text)
    if local is not None and local.kind in ("function", "method"):
        return local, None
    # Every declaration of that name, narrowed to the caller's crate when there
    # are several -- two crates may each have an ``Error::regex``, and a name
    # lookup would pick one by order. Still several: no edge.
    hits = [
        s for s in candidates_by_name.get(text, ())
        if s.kind in ("function", "method")
    ]
    if len(hits) > 1 and crates is not None:
        own = crates.crate_dir(file_path)
        hits = [s for s in hits if own is not None and crates.crate_dir(s.path) == own]
    return (hits[0], None) if len(hits) == 1 else None


def _rust_function_in_module(
    path: str,
    file_path: str,
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
) -> tuple[Symbol, float | None] | None:
    """The free function ``path`` (``crate::b::handler``) names, or ``None``.

    A free function's name carries only its inline ``mod`` path, never its
    file module, so the full text names nothing. The module part is resolved
    to the file that declares it (``_InTreeCrates``, the standard ``b.rs`` /
    ``b/mod.rs`` layout) and the function of that name IN that file is the
    target. Without a crate layout to read, only an unambiguous name resolves:
    with two same-named functions the bare lookup would pick one by order.
    """
    module, _, name = path.rpartition("::")
    functions = [s for s in candidates_by_name.get(name, ()) if s.kind == "function"]
    target_file = crates.resolve(file_path, module) if crates is not None and module else None
    if target_file is not None:
        functions = [s for s in functions if s.path == target_file]
    elif module.split("::", 1)[0] not in ("crate", "self", "super"):
        # ``use std::cmp::max`` / ``serde_json::from_str``: outside the tree,
        # so a same-named function of this repo is not it.
        return None
    return (functions[0], None) if len(functions) == 1 else None


#: Types every Rust module can name without a ``use`` (the std prelude's).
_RUST_PRELUDE_TYPES = frozenset({"Vec", "String", "Option", "Result", "Box", "str"})


def _rust_type_is_external(
    type_text: str, use_aliases: dict[str, str], crates: "_InTreeCrates | None",
) -> bool:
    """Positive evidence that a receiver type is NOT this repo's (WI-lirik).

    A prelude type (``Vec<u8>``), a path rooted outside the tree
    (``std::collections::HashMap``), or a name a ``use`` brought in from
    outside it (``use std::collections::VecDeque``). A type parameter
    (``inner: T``), a first-party type, or a name nothing explains is not
    evidence, and returns False: the short-name fallback then runs.
    """
    def outside(path: str) -> bool:
        head = path.split("::", 1)[0]
        in_tree = crates is not None and head in crates.by_name
        return head not in ("crate", "self", "super", "Self") and not in_tree

    base = type_text.split("<", 1)[0].strip().lstrip("&").strip()
    if "::" in base:
        return outside(base.lstrip(":"))
    if base in _RUST_PRELUDE_TYPES:
        return True
    imported = use_aliases.get(base)
    return imported is not None and "::" in imported and outside(imported)


def _rust_declaring_owner(
    node: "tree_sitter.Node", source: bytes,
) -> "tuple[str, str] | None":
    """Who declares the method ``node``: ``("trait", T)`` or ``("type", X)``.

    ``("trait", T)`` for a method in ``trait T { .. }`` or in
    ``impl T for X { .. }``; ``("type", X)`` for one in ``impl X { .. }``;
    ``None`` for a free function. A trait's method and its implementations
    share an owner: they are one method, declared once and implemented
    several times. Two different owners are two unrelated methods that happen
    to share a spelling (INV-hupis).
    """
    parent = node.parent
    while parent is not None and parent.type not in ("impl_item", "trait_item", "function_item"):
        parent = parent.parent
    if parent is None or parent.type == "function_item":
        return None
    if parent.type == "trait_item":
        name_node = _find_child_by_field(parent, "name")
        return ("trait", node_text(name_node, source)) if name_node is not None else None
    trait_node = _find_child_by_field(parent, "trait")
    type_node = _find_child_by_field(parent, "type")
    if trait_node is not None:
        return ("trait", _normalize_rust_type_to_bare_name(node_text(trait_node, source)) or "")
    if type_node is not None:
        return ("type", _normalize_rust_type_to_bare_name(node_text(type_node, source)) or "")
    return None  # pragma: no cover - an impl always names a type


def _rust_use_path_function(
    path: "str | None",
    file_path: str,
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
) -> "Symbol | None":
    """The in-tree free function a call's ``use`` path names, or ``None`` (WI-lirik).

    ``use crate::config::parse_configs; parse_configs(..)`` and ``use
    app::config; config::parse_configs(..)`` name ONE function, in the module
    file the path resolves to. A bare-name lookup returns whichever
    same-named function registered last, which makes the call graph depend
    on file order: one walk order binds a ``#[cfg(test)]`` helper of the same
    name, another does not.

    Positive evidence only: the path's module must resolve to a file in the
    tree, and that file must declare exactly one free function of the name.
    Anything else -- an external path, a type's associated function
    (``Thing::new``), a module no file declares -- returns ``None`` and the
    caller's existing strategies run unchanged.
    """
    if not path or crates is None:
        return None
    module, _, _name = path.rpartition("::")
    if not module or crates.resolve(file_path, module) is None:
        return None
    hit = _rust_function_in_module(path, file_path, candidates_by_name, crates)
    return hit[0] if hit is not None else None


#: ``_rust_type_meaning``'s answer when a file's ``use`` declarations do not
#: settle what a name means (two bindings, or a ``crate`` / ``self`` /
#: ``super`` path the layout cannot follow).
_RUST_MEANING_UNKNOWN = ("?", "")

def _rust_top_level_use_paths(name: str, bindings: "list[tuple[str, str, str, tuple[str, ...]]]") -> set[str]:
    """The paths the file's top-level ``use`` declarations bind ``name`` to."""
    return {
        path for kind, local, path, mods in bindings
        if kind == _USE_NAME and local == name and not mods
    }


def _rust_type_meaning(
    file: str,
    name: str,
    bindings: "list[tuple[str, str, str, tuple[str, ...]]]",
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
) -> "tuple[str, str] | None":
    """What the bare type name ``name`` means at the top level of ``file``.

    ``(module file, item path)`` for a top-level ``use`` whose path the crate
    layout follows into the tree (``use b::Doc;`` -> ``("b/src/lib.rs",
    "Doc")``) or a type the file declares (``(file, name)``); ``("", path)``
    for a ``use`` path that leaves the tree (a library);
    ``_RUST_MEANING_UNKNOWN`` when the ``use`` declarations do not settle it;
    ``None`` when the file binds nothing of the name (the prelude, a glob,
    or no such type)."""
    paths = _rust_top_level_use_paths(name, bindings)
    if len(paths) > 1:
        return _RUST_MEANING_UNKNOWN
    if paths:
        path = paths.pop()
        located = crates.locate(file, path) if crates is not None else None
        if located is not None:
            return (located[0], "::".join(located[1]))
        if path.split("::", 1)[0] in ("crate", "self", "super"):
            return _RUST_MEANING_UNKNOWN
        return ("", path)
    if any(
        s.path == file and s.kind in _RUST_TYPE_KINDS
        for s in candidates_by_name.get(name, ())
    ):
        return (file, name)
    return None


def _rust_return_type_seen_from(
    type_name: str,
    declaring_file: str,
    caller_file: str,
    bindings_of: "Callable[[str], list[tuple[str, str, str, tuple[str, ...]]]]",
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
) -> "str | None":
    """A declared return type, as the CALLER of the function must read it (WI-zosik).

    ``-> Doc`` is written in the declaring file and means what that file's
    ``use`` makes ``Doc`` mean; a receiver typed by it is read in the
    caller's file, by the caller's imports. Two crates that each declare a
    ``Doc`` then share the answer, and the caller's ``Doc`` wins. So:

    * the bare name is passed on when the tree declares fewer than two
      types of the name, or the two files mean the same type
      (``_rust_type_meaning``);
    * otherwise the declaring file's ``use`` path is passed on when the
      caller reads that path to the same place (``b::Doc``: an in-tree crate
      or a library whose head the caller does not rebind, a ``crate::`` path
      inside one crate); a path the edge pass follows as a written type;
    * otherwise the bare name when the caller binds no type of that name
      (nothing for it to be misread as), and ``None`` when it does: two
      same-named types with nothing to choose between them leave the call
      without a receiver type.
    """
    if declaring_file == caller_file or sum(
        1 for s in candidates_by_name.get(type_name, ()) if s.kind in _RUST_TYPE_KINDS
    ) < 2:
        # One file, or one type of the name in the tree: nothing to misread
        # it as among the tree's types, and the caller's import table follows
        # a re-export (``pub use frontiers::Frontiers;``) that the layout
        # comparison below would count as a different place.
        return type_name
    declaring = bindings_of(declaring_file)
    calling = bindings_of(caller_file)
    meant = _rust_type_meaning(declaring_file, type_name, declaring, candidates_by_name, crates)
    here = _rust_type_meaning(caller_file, type_name, calling, candidates_by_name, crates)
    if meant == _RUST_MEANING_UNKNOWN:
        return None
    if meant == here:
        return type_name
    paths = _rust_top_level_use_paths(type_name, declaring)
    if meant is not None and len(paths) == 1:
        path = paths.pop()
        head = path.split("::", 1)[0]
        rebound = any(local == head for _, local, _, mods in calling if not mods)
        located = crates.locate(caller_file, path) if crates is not None else None
        reads_alike = (
            (located[0], "::".join(located[1])) == meant if located is not None
            else meant[0] == "" and head not in ("crate", "self", "super")
        )
        if reads_alike and not rebound:
            return path
    return type_name if here is None else None


def _rust_free_fn_return_types(
    file_path: str,
    file_functions: "list[Symbol]",
    use_aliases: dict[str, str],
    candidates_by_name: "dict[str, list[Symbol]]",
    crates: "_InTreeCrates | None",
    declared_return_type: "dict[str, str]",
    bindings_of: "Callable[[str], list[tuple[str, str, str, tuple[str, ...]]]] | None" = None,
) -> "Callable[[str], str | None]":
    """What a plain call ``name(..)`` in ``file_path`` returns, by declared type (INV-hupis).

    ``let db = get_db(); db.execute()`` and ``get_db().execute()`` type their
    receiver from ``get_db``'s signature. The function is the one the name
    reaches, on evidence, in this order: the single free function of that
    name declared in this file; the function the file's ``use`` path names
    (``_rust_use_path_function``); the single free function of that name in
    the whole tree. Two candidates at any step with nothing to choose between
    them answer ``None``: an untyped receiver is unresolved, a wrongly typed
    one is a false edge. A tuple-struct constructor, a closure variable or an
    external function has no function symbol and answers ``None`` too.

    A function declared in ANOTHER file returns a type named in that file's
    scope; ``bindings_of`` (every file's ``use`` bindings) lets the answer be
    put in the caller's terms (``_rust_return_type_seen_from``, WI-zosik).

    ``declared_return_type`` maps a function's symbol id to its return type.
    The analyzer fills it in pass 1 from the return type's home,
    ``FileAnalysis.method_return_types`` (ADR-0058): the cross-file registry
    built from that home is keyed by bare name, first writer wins, and could
    answer for another module's ``get_db``.
    """
    own: dict[str, list[Symbol]] = {}
    for sym in file_functions:
        if sym.kind == "function":
            own.setdefault(sym.name, []).append(sym)

    def return_type(name: str) -> "str | None":
        here = own.get(name, [])
        if len(here) > 1:
            return None
        target = here[0] if here else _rust_use_path_function(
            use_aliases.get(name), file_path, candidates_by_name, crates,
        )
        if target is None and name not in use_aliases:
            everywhere = [
                c for c in candidates_by_name.get(name, ()) if c.kind == "function"
            ]
            target = everywhere[0] if len(everywhere) == 1 else None
        if target is None:
            return None
        declared = declared_return_type.get(target.id)
        if declared is None or bindings_of is None:
            return declared
        return _rust_return_type_seen_from(
            declared, target.path, file_path, bindings_of, candidates_by_name, crates,
        )

    return return_type



#: Constructs whose pattern binds a name over the code they hold: a closure's
#: parameters, a ``for`` loop's pattern, a ``match`` arm's pattern, an
#: ``if let`` / ``while let`` condition's patterns (``_rust_binding_in_force``).
_RUST_PATTERN_SCOPES: dict[str, str] = {
    "closure_expression": "parameters",
    "for_expression": "pattern",
    "match_arm": "pattern",
    "if_expression": "condition",
    "while_expression": "condition",
}


def _rust_names_in(node: "tree_sitter.Node", source: bytes) -> set[str]:
    """Every identifier written under ``node``: the names a pattern may bind
    (a guard's or a condition's uses are counted too, which can only make
    the caller say "not known")."""
    return {node_text(n, source) for n in iter_tree(node) if n.type == "identifier"}


#: What binds a name at a use (``_rust_binding_in_force``): a plain ``let``
#: with no written type (its value), a binding whose type the source writes
#: (a ``let x: T``, a function parameter), or what cannot be told.
_RUST_LET = "let"
_RUST_WRITTEN = "written"
_RUST_UNKNOWN = "unknown"


def _rust_binding_in_force(
    name: str, use: "tree_sitter.Node", source: bytes,
) -> "tuple[str, tree_sitter.Node | None]":
    """What binds ``name`` at ``use``: ``(_RUST_LET, value)`` for a plain
    ``let name = <value>;`` with no written type, ``(_RUST_WRITTEN, None)``
    for a ``let name: T`` or a parameter ``name: T`` of the enclosing
    function, ``(_RUST_UNKNOWN, None)`` for anything else or when what binds
    the name there cannot be told.

    Walked outward from ``use`` to its function: in each enclosing block the
    statements BEFORE the one holding ``use`` are read from the last, so a
    shadowing ``let`` replaces an earlier one from its end on (``let x =
    x.b();`` reads the earlier ``x`` in its own value), and a ``let`` in a
    block that ended before ``use`` is never seen. A closure parameter, a
    ``for`` / ``match`` / ``if let`` / ``while let`` pattern of the name, or a
    destructuring ``let`` that names it, on the way out: not told (the value
    is a pattern's part). At the function, its parameters."""
    child, node = use, use.parent
    while node is not None and node.type != "function_item":
        if node.type == "block":
            for stmt in reversed(node.named_children):
                if stmt.start_byte >= child.start_byte or stmt.type != "let_declaration":
                    continue
                pattern = stmt.child_by_field_name("pattern")
                if pattern is None or name not in _rust_names_in(pattern, source):
                    continue
                if pattern.type != "identifier":
                    return _RUST_UNKNOWN, None
                if stmt.child_by_field_name("type") is not None:
                    return _RUST_WRITTEN, None
                return _RUST_LET, stmt.child_by_field_name("value")
        field = _RUST_PATTERN_SCOPES.get(node.type)
        binder = node.child_by_field_name(field) if field is not None else None
        # A condition binds through its ``let`` patterns only: the rest of it
        # is uses.
        patterns = [binder] if binder is not None and field != "condition" else [
            p for c in (iter_tree(binder) if binder is not None else ())
            if c.type == "let_condition"
            for p in (c.child_by_field_name("pattern"),) if p is not None
        ]
        if any(name in _rust_names_in(p, source) for p in patterns):
            return _RUST_UNKNOWN, None
        child, node = node, node.parent
    params = node.child_by_field_name("parameters") if node is not None else None
    for param in params.named_children if params is not None else ():
        pattern = param.child_by_field_name("pattern") if param.type == "parameter" else None
        if pattern is not None and name in _rust_names_in(pattern, source):
            plain = pattern.type == "identifier" or (
                pattern.type == "mut_pattern" and pattern.named_child_count == 2
            )
            return (_RUST_WRITTEN if plain else _RUST_UNKNOWN), None
    return _RUST_UNKNOWN, None


def _rust_unwrapped_value(
    value: "tree_sitter.Node | None",
) -> "tree_sitter.Node | None":
    """``value`` seen through parentheses and ``&`` / ``&mut``, and nothing
    else: ``(f())``, ``&f()``, ``&mut (f())`` are ``f()``."""
    while value is not None and value.type in (
        "parenthesized_expression", "reference_expression",
    ):
        value = (
            value.child_by_field_name("value") if value.type == "reference_expression"
            else next((c for c in value.children if c.is_named), None)
        )
    return value


def _rust_callee_name_token(callee: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The token that NAMES the callee of a call expression.

    ``callee`` is the call's function part with a turbofish taken off. The
    identifier of a bare call (``f()``), the field of a method call (``b`` in
    ``a.b()``), the last segment of a path (``b`` in ``a::b()``).
    """
    if callee.type == "field_expression":
        return _find_child_by_field(callee, "field")
    if callee.type == "scoped_identifier":
        return _find_child_by_field(callee, "name")
    return callee


def _rust_stamp_callee_token(
    edges: list[Edge], first_new: int, callee: "tree_sitter.Node", source: bytes,
) -> None:
    """Stamp ``callee_token``, ``[line, byte column]`` of the callee's name
    token, on the ``calls`` edges one call expression produced.

    ``Edge.line`` is where the call EXPRESSION starts: for a method of a
    chain written over several lines, the line of the chain's first token.
    The token is where a semantic backend's index records the same call.
    Only an edge whose callee the token names gets it (its callee's last name
    segment is the token's text): ``use other::fetch as g; g()`` reaches
    ``fetch`` through the token ``g``. The meta dict is replaced, not
    mutated: producers share dict literals across edges.
    """
    token = _rust_callee_name_token(callee)
    if token is None:
        return  # pragma: no cover - a field or path callee always has its name
    text = node_text(token, source)
    for edge in edges[first_new:]:
        if edge.edge_type != "calls":
            continue
        name = callee_name_of(
            edge.dst, meta=edge.meta,
            dst_ref_name=edge.dst_ref.name if edge.dst_ref is not None else None,
        )
        # A minted id spells a path's ``::`` as ``..``; a path broken over two
        # lines keeps its layout in the name.
        if name.replace("::", ".").rsplit(".", 1)[-1].strip() != text:
            continue
        edge.meta = {
            **(edge.meta or {}),
            "callee_token": [token.start_point[0] + 1, token.start_point[1]],
        }


def _rust_path_call(
    inner: "tree_sitter.Node", call: "tree_sitter.Node", source: bytes,
) -> "tuple[str, str, str]":
    """A path call's callee, the full scoped name the call arm looks it up by,
    and the mark a bind on that name carries: ``Foo::bar()``, ``Foo::<T>::bar()``
    (type arguments left out: ``Foo::bar``), ``Self::bar()`` (the impl's type
    in place of ``Self``, marked ``own_type``). ``inner`` is the call's
    ``scoped_identifier``."""
    name_node = _find_child_by_field(inner, "name")
    path_node = _find_child_by_field(inner, "path")
    callee_name = node_text(name_node, source) if name_node else node_text(inner, source)
    full_scoped_name: str | None = None
    qual_by = resolved_by.QUALIFIED
    # Build clean scoped name stripping type args:
    # "PublicParams::<E1,E2>::setup" → "PublicParams::setup"
    if path_node and path_node.type == "generic_type":
        type_id = next(
            (c for c in path_node.children if c.type == "type_identifier"), None,
        )
        if type_id and callee_name:
            full_scoped_name = f"{node_text(type_id, source)}::{callee_name}"
    if full_scoped_name is None:
        full_scoped_name = node_text(inner, source)
    # Resolve Self:: to actual type name from enclosing impl block
    if full_scoped_name.startswith("Self::"):
        impl_type = _get_impl_target(call, source)
        if impl_type:
            full_scoped_name = f"{impl_type}::{full_scoped_name[6:]}"
            qual_by = resolved_by.OWN_TYPE
    return callee_name, full_scoped_name, qual_by


class _RustReceiver(NamedTuple):
    """What the call arm knows about a method call's receiver
    (``_rust_method_receiver``)."""

    #: The type a method of THIS file is looked up on.
    recv_type: str | None
    #: The ``receiver_type_hint`` a stub of the call states.
    hint: str | None
    #: The type kept for the module slot of an external call (WI-dizag).
    field_type: str | None
    #: Whether a same-named type of this file may be the one meant: not for a
    #: type carried as a path (``db::Conn``), which names another module's.
    look_here: bool
    #: The type came from ``self`` or a ``self``-rooted field chain.
    through_field: bool
    #: The mark a bind on ``recv_type`` carries.
    typed_by: str
    #: A path type the file's table is to learn (``_follow``).
    follow: str | None


def _rust_method_receiver(
    value_node: "tree_sitter.Node | None",
    call: "tree_sitter.Node",
    source: bytes,
    analyzer: "RustAnalyzer | None",
    var_types: dict[str, str],
    var_type_paths: dict[str, str],
    free_fn_return_type: "Callable[[str], str | None] | None",
) -> _RustReceiver:
    """The receiver of the method call ``call`` (its ``value_node``) as the
    call arm types it: ``self`` and a ``self``-rooted field chain (the impl's
    type, the struct field registry), a var-rooted field chain (reported, not
    bound), a typed local or parameter, a call whose return type the
    analyzer knows. One function for the arm and for the producing calls a
    ``receiver_origin`` states, so that an origin states a producing call as
    a stub of it would."""
    recv_type: str | None = None
    hint: str | None = None
    field_type: str | None = None
    look_here = True
    through_field = False
    typed_by = resolved_by.RECEIVER_TYPE
    follow: str | None = None
    if value_node is not None and analyzer is not None:
        # ``self`` is the impl's type; the shared walker answers
        # nothing in a run whose structs declare no field.
        impl_type = _get_impl_target(call, source)
        recv_type = (
            impl_type if value_node.type == "self"
            else analyzer.resolve_receiver_type(value_node, source, impl_type)
        )
        if recv_type is not None:
            field_type = recv_type
            through_field = True
            # ``self.m()``: the impl's own type; ``self.f.m()``: the field's type.
            typed_by = (
                resolved_by.OWN_TYPE if value_node.type == "self"
                else resolved_by.RECEIVER_TYPE
            )
        elif value_node.type == "field_expression" and var_types:
            # A VAR-ROOTED field chain, ``h.f.write_all(..)`` with ``h`` a
            # typed parameter or local: ``resolve_var_field_chain`` is the
            # sibling of the ``self`` walk. Its type is reported, not
            # bound here (WI-dizag).
            field_type = analyzer.resolve_var_field_chain(value_node, source, var_types)
            hint = field_type
    if recv_type is None and value_node is not None:
        if value_node.type == "identifier":
            recv_name = node_text(value_node, source)
            recv_type = var_types.get(recv_name)
            # A type carried as a path (another file's return
            # type, ``_rust_return_type_seen_from``) is read
            # like one the source writes.
            written = var_type_paths.get(recv_name) or (
                recv_type if recv_type and "::" in recv_type else None
            )
            look_here = not (written and "::" in written)
            hint = written or recv_type
            if not look_here:
                follow = written
        elif value_node.type == "call_expression":
            # ``Cmd::parse().run()``: the receiver ``Cmd::parse()`` yields
            # ``Cmd`` (associated-fn path); ``get_db().execute()`` the
            # declared return type of ``get_db`` (WI-lohup).
            recv_type = _infer_type_from_rust_rhs(
                value_node, source, var_types,
                getattr(analyzer, "_method_return_type_registry", None) or {},
                free_fn_return_type,
            )
            hint = recv_type
            if recv_type and "::" in recv_type:
                look_here = False
                follow = recv_type
    elif recv_type is not None:
        hint = recv_type
    return _RustReceiver(
        recv_type, hint, field_type, look_here, through_field, typed_by, follow,
    )


def _rust_unresolved_slots(
    inner: "tree_sitter.Node",
    source: bytes,
    full_scoped_name: "str | None",
    callee_name: str,
    is_method_call: bool,
    use_aliases: dict[str, str],
    _var_types: dict[str, str],
    _var_type_paths: dict[str, str],
    field_receiver_type: "str | None",
    analyzer: "RustAnalyzer | None",
    free_fn_return_type: "Callable[[str], str | None] | None",
) -> "tuple[str, str, ExternalRef | None, bool]":
    """The module and name slots of an unresolved call's stub, and whether a
    ``use`` binding or an absolute path named its module explicitly.

    Returns ``(module_hint, unresolved_name, ext_ref, has_explicit_binding)``.
    Consult use_aliases (WI-volob / WI-mafik) to attribute the external call
    to its source module via the structured ExternalRef. Three cases:
    (1) qualified ``fs::read_to_string``: ``fs`` is in use_aliases, resolved
    to ``std::fs`` for the module slot. (2) bare ``write`` after ``use
    std::fs::write`` (a bare CALL: a method call ``w.write(b)`` is never the
    import of its name): ``std::fs::write`` is split into module + name; an
    explicit use binding takes precedence over the generic-trait-method
    guard, because the binding tells exactly which module owns the callable.
    (3) aliased terminal ``mkdir`` after ``use ... as mkdir``: same as (2),
    the name field gets the underlying ``create_dir``, not the alias. All
    three short-circuit the 6-seg dst rebuild path and its parsing hazards
    (WI-tihup). Then, for a method call, the receiver's type recovered by
    the three arms below.
    """
    ext_ref: ExternalRef | None = None
    module_hint = "external"
    unresolved_name = full_scoped_name or callee_name
    has_explicit_binding = False
    if full_scoped_name and "::" in full_scoped_name:
        head, _, tail = full_scoped_name.partition("::")
        # The ABSOLUTE path, then one split on
        # its last ``::``. In call position the
        # last segment is the callee and the
        # rest is the item that owns it (a
        # module, a type, an enum), which is the
        # (module, name) pair the slots carry:
        # ``fs::File::open`` after ``use
        # std::fs;`` is module ``std::fs::File``
        # + name ``open``, and a path written in
        # full splits the same way (INV-duzom).
        absolute: str | None = None
        if head in use_aliases:
            absolute = f"{use_aliases[head]}::{tail}"
        elif (
            (head in _RUST_ABSOLUTE_PATH_ROOTS
             or full_scoped_name.startswith("::"))
            and _PLAIN_RUST_PATH.fullmatch(
                full_scoped_name,
            )
        ):
            absolute = full_scoped_name.lstrip(":")
        if absolute is not None:
            mod, _, name = absolute.rpartition("::")
            module_hint = mod
            unresolved_name = name
            ext_ref = ExternalRef(
                lang="rust",
                module_path=mod,
                name=name,
            )
            has_explicit_binding = True
    elif callee_name in use_aliases and not is_method_call:
        # A BARE call only. ``use std::fs::write;`` binds the function
        # ``write``; ``w.write(b)`` is a method of ``w``'s type, and a
        # ``use`` never binds the name written after a ``.``.
        full_path = use_aliases[callee_name]
        if "::" in full_path:
            mod, _, name = full_path.rpartition("::")
            module_hint = mod
            unresolved_name = name
            ext_ref = ExternalRef(
                lang="rust",
                module_path=mod,
                name=name,
            )
            has_explicit_binding = True
    # A TYPED receiver whose type is EXTERNAL
    # must keep its type. The typed strategies
    # above (1.5 / 1.8 / 1.9) resolve
    # ``Type::method`` against first-party
    # symbols only, so an external receiver
    # type misses, ``resolved`` stays False,
    # and control arrives here — where the
    # module slot would otherwise be rebuilt
    # from ``use_aliases`` alone, and a METHOD
    # name is never in ``use_aliases``. The
    # edge would then carry the bare
    # ``external`` placeholder, which
    # ``_lookup_named_entry`` refuses
    # (correctly — an untyped method call must
    # not match a method-kind entry), leaving
    # the method half of rust.yaml unreachable
    # (INV-linub L3).
    #
    # DELIBERATELY NARROW. This changes the
    # module SLOT only; it does NOT set
    # ``has_explicit_binding``, so which edges
    # get emitted — including the
    # generic-trait-method suppression below —
    # does not change. Widening emission is a
    # separate question.
    if (
        not has_explicit_binding
        and is_method_call
        and (_var_types or _var_type_paths)
    ):
        _recv = inner.child_by_field_name("value")
        if (
            _recv is not None
            and _recv.type == "identifier"
        ):
            _rn = node_text(_recv, source)
            _rt = _var_types.get(_rn)
            _full = use_aliases.get(_rt) if _rt else None
            # The alias must be a PATH. A
            # single-segment alias carries no
            # module and would put a bare type
            # name in the module slot.
            if not (_full and "::" in _full):
                # ...and when the type was never
                # imported BY NAME there is no
                # alias to find, however plainly
                # the source wrote the path:
                # `f: &mut std::fs::File` is
                # normalized to `File`, and
                # `File` is not in use_aliases
                # because nothing was imported.
                # Fall back to the path the
                # source actually wrote.
                _full = _var_type_paths.get(_rn) or _rt
            # A community type token stands for a library type's whole
            # path and has no ``::`` of its own.
            if _full and ("::" in _full or is_community_token(_full)):
                module_hint = _full
                ext_ref = ExternalRef(
                    lang="rust",
                    module_path=_full,
                    name=callee_name,
                )
    # The FIELD receiver's type, when the
    # identifier arm above found nothing. The
    # arm above requires ``_recv.type ==
    # "identifier"``, so ``self.f.write_all(..)``
    # never reaches it -- the receiver node is a
    # ``field_expression``. Strategy 1.5 already
    # resolved that chain through the struct
    # field-type registry; this is the same
    # module-slot recovery applied to the type it
    # computed (WI-dizag).
    #
    # Same narrowness as the identifier arm:
    # module SLOT only, ``has_explicit_binding``
    # untouched, so which edges get emitted --
    # including the generic-trait-method
    # suppression below -- does not change.
    if (
        ext_ref is None
        and not has_explicit_binding
        and is_method_call
        and field_receiver_type
    ):
        # A scoped type names its own module;
        # a bare one needs the use-alias that
        # brought it in (``use std::fs::File``).
        _ft = field_receiver_type
        _fpath = (
            _ft if "::" in _ft
            else use_aliases.get(_ft)
        )
        if _fpath and "::" in _fpath:
            module_hint = _fpath
            ext_ref = ExternalRef(
                lang="rust",
                module_path=_fpath,
                name=callee_name,
            )
    # The CHAINED receiver's type, when neither
    # arm above found one.
    # ``File::create(p)?.write_all(..)`` leaves no
    # intermediate variable for the var_types
    # walker, so the identifier arm cannot see it
    # and the field arm does not apply. Strategy
    # 1.9 above infers the type through
    # ``_infer_type_from_rust_rhs`` but uses it
    # only for the in-repo ``Type::method``
    # lookup, which an EXTERNAL type misses. This
    # is the same module-slot recovery the other
    # two arms perform, applied to that inferred
    # type, and qualified the same way: a scoped
    # type names its own module, a bare one needs
    # the ``use`` alias that brought it in, so the
    # slot carries ``std::fs::File`` rather than
    # the bare ``File`` the helper returns
    # (WI-papar).
    #
    # Same narrowness as the other two arms:
    # module SLOT only. ``has_explicit_binding``
    # is untouched, so which edges get emitted --
    # including the generic-trait suppression
    # below -- does not change.
    # TWO GUARDS:
    #
    # (a) THE CALL'S OWN CALLEE MUST NOT BE A
    #     PROJECTOR. In `File::create(p).unwrap()`
    #     the receiver of `unwrap` is the
    #     `Result<File, E>`, not the `File`, so
    #     carrying `std::fs::File` here attributes
    #     `unwrap` to a type that does not declare
    #     it.
    #
    # (b) THE RECEIVER MUST HAVE BEEN UNWRAPPED.
    #     `File::create(p)` evaluates to a RESULT;
    #     only `File::create(p)?` or
    #     `File::create(p).unwrap()` evaluates to a
    #     `File`. Nothing here knows whether a
    #     library associated function is fallible,
    #     so a RAW `Type::assoc()` receiver is
    #     withheld -- the standing discipline is to
    #     withhold, never pick-first.
    _proj_call = callee_name in _RUST_RESULT_PROJECTORS
    if (
        ext_ref is None
        and not has_explicit_binding
        and is_method_call
        and not _proj_call
    ):
        _cr = inner.child_by_field_name("value")
        _unwrapped = False
        if _cr is not None:
            if _cr.type == "try_expression":
                _unwrapped = True
            elif _cr.type == "call_expression":
                _cf = _find_child_by_field(_cr, "function")
                if (
                    _cf is not None
                    and _cf.type == "field_expression"
                ):
                    _cfl = _find_child_by_field(_cf, "field")
                    _unwrapped = (
                        _cfl is not None
                        and node_text(_cfl, source)
                        in _RUST_RESULT_PROJECTORS
                    )
        if not _unwrapped:
            _cr = None
        _ct = (
            _infer_type_from_rust_rhs(
                _cr, source, _var_types,
                getattr(
                    analyzer,
                    "_method_return_type_registry",
                    None,
                ) or {},
                free_fn_return_type,
            )
            if _cr is not None
            and _cr.type in (
                "call_expression", "try_expression",
            )
            else None
        )
        # `_infer_type_from_rust_rhs` normalises a
        # scoped path to a BARE name, so
        # `std::fs::File::create(p)?` comes back as
        # `File` and the written path is gone --
        # the package-stripped hazard ADR-0051
        # names. Recover it from the source the
        # way `_var_type_paths` does for
        # annotations: a scoped callee names its
        # own module.
        _written = None
        _inner_call = _cr
        for _ in range(4):
            if _inner_call is None:
                break
            if _inner_call.type == "try_expression":
                _inner_call = next(
                    (c for c in _inner_call.children
                     if c.is_named), None,
                )
                continue
            break
        if (
            _inner_call is not None
            and _inner_call.type == "call_expression"
        ):
            _icf = _find_child_by_field(
                _inner_call, "function",
            )
            if (
                _icf is not None
                and _icf.type == "scoped_identifier"
            ):
                _ip = _find_child_by_field(_icf, "path")
                if _ip is not None:
                    _written = node_text(_ip, source)
        _cpath = (
            _ct if _ct and "::" in _ct
            else (use_aliases.get(_ct) if _ct else None)
            or (_written if _written and "::" in _written
                else None)
            # A library producer's result, typed by the library-signature
            # rows: ``Command::new(..).spawn()?.wait_with_output()`` (WI-rupah).
            or (_rust_library_type(_cr, source, use_aliases, _var_type_paths)
                if _cr is not None else None)
        )
        # EXTERNAL types only, as the arm's purpose says. An in-tree type in
        # the slot (``crate::search::SearchWorkerBuilder`` for ripgrep's
        # ``builder.preprocessor(..)?.preprocessor_globs(..)``) names no
        # library, carries no receiver type the shared pass reads, and kept
        # the call from being bound at all.
        if (
            _cpath and "::" in _cpath
            and _rust_type_is_external(
                _cpath, use_aliases,
                analyzer.in_tree_crates() if analyzer is not None else None,
            )
        ):
            module_hint = _cpath
            ext_ref = ExternalRef(
                lang="rust",
                module_path=_cpath,
                name=callee_name,
            )
    return module_hint, unresolved_name, ext_ref, has_explicit_binding


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    local_symbols: dict[str, Symbol],
    global_symbols: dict[str, Symbol],
    run_id: str,
    resolver: "NameResolver",
    use_aliases: dict[str, str],
    methods_by_short_name: "dict[str, list[Symbol]] | None" = None,
    span_index: SymbolsAt | None = None,
    field_type_registry: dict[str, dict[str, str]] | None = None,
    analyzer: "RustAnalyzer | None" = None,
    kind_index: dict[str, list[Symbol]] | None = None,
    var_types: ScopedVarTypes | None = None,
    var_type_paths: ScopedVarTypes | None = None,
    file_functions: list[Symbol] | None = None,
    free_fn_return_type: "Callable[[str], str | None] | None" = None,
    import_scope: ImportScope | None = None,
    decls_by_path: "dict[tuple[str, str], list[Symbol]] | None" = None,
    file_structs: "list[Symbol] | None" = None,
    in_file_globs: "dict[tuple[str, ...], list[tuple[str, ...]]] | None" = None,
) -> list[Edge]:
    """Extract call, construction and import edges from a file.

    Uses iterative tree traversal to avoid RecursionError on deeply nested code.

    Args:
        use_aliases: Dict mapping local names to import paths for disambiguation.
        field_type_registry: Aggregated struct field types for receiver resolution.
        analyzer: RustAnalyzer instance for resolve_receiver_type() calls.
        methods_by_short_name: Every method and free function of the run by
            short name, foreign declarations left out; read only to tell
            whether all methods of a name are one trait's.
        span_index: Optional line-span index for enclosing function detection.
            Built from global_symbols to avoid name collisions in symbol_by_name.
        kind_index: Multi-value short-name → [Symbol] index used by the
            impl_item handler for trait-vs-struct disambiguation
            (BUG-04 / WI-milak). Populated by ``RustAnalyzer.register_symbol``.
            When None or empty (synthetic callers that bypass
            ``register_symbol``), the impl_item handler returns no
            trait_sym for any name and the unresolved-trait branch
            handles edge emission.
        var_types: Optional per-function ``var_name -> type_name`` bindings
            from ``_extract_var_types_rust`` (WI-titor, INV-zabud); a call
            reads the ones its own function made. When provided,
            ``receiver.method()`` calls whose
            ``receiver`` is a bound variable resolve directly to
            ``{ReceiverType}::{method}`` — a strategy that fires
            between the self-field path (Strategy 1.5) and the
            short-name fallback (Strategy 2), bypassing the
            generic-trait-method blocklist for receivers with known
            types.
        file_functions: Every function / method this file declares (the
            per-file list, not the one-per-name ``local_symbols``). A bare
            identifier call binds the free function its own module declares
            (INV-lopus).
        import_scope: This file's import table (``_rust_import_scope``):
            which names a ``use`` or ``mod`` binds to which file. A path
            call whose head it binds is the shared pass's to resolve.
        decls_by_path: The run's declarations by ``(file, qualified name)``,
            for a path call rooted at ``crate`` / ``self`` / ``super`` / an
            in-tree crate (``_rust_path_target``).
        file_structs: This file's structs: a bare ``Wrapper(x)`` constructs
            the tuple struct its own module declares.
        in_file_globs: The wildcard imports of this file that open a module
            of this file (``_rust_in_file_globs``).
    """
    _caller_path = str(file_path)
    edges: list[Edge] = []
    file_id = make_file_id("rust", str(file_path))
    file_anchor = file_anchor_symbol("rust", str(file_path), PASS_ID, run_id)
    # What the call being walked sees; set per call from the two scoped maps.
    _var_types: dict[str, str] = {}
    _var_type_paths: dict[str, str] = {}
    # Hoisted out of the iter_tree loop so the impl_item ``_lookup_trait``
    # closure doesn't trigger ruff B023
    # (function-definition-does-not-bind-loop-variable). The contents
    # don't change across nodes within a single file (WI-milak / BUG-04).
    _trait_kind_index = kind_index if kind_index is not None else {}
    # This file's FREE functions by qualified name, so a bare call binds to
    # the item its OWN module declares. ``local_symbols`` keeps one symbol
    # per short name, and the last same-named declaration in the file wins:
    # with ``extern "C" { fn now(); }`` at the root and ``mod helpers {
    # pub fn now() }`` below it, a root-level ``now()`` would bind to
    # ``helpers::now`` -- an item Rust does not even put in that scope (a
    # module's items are visible only inside it, or through a ``use``). Only
    # a BARE identifier call asks this; a method or path call is untouched
    # (INV-lopus).
    _free_fns_by_qname: dict[str, Symbol] = {
        s.qualified_name: s for s in (file_functions or ())
        if s.kind == "function" and s.qualified_name
    }
    # What a bare call can reach in its own module: those functions, and a
    # tuple struct (``Wrapper(x)``) when no function has its name.
    _items_by_qname: dict[str, Symbol] = {
        s.qualified_name: s for s in (file_structs or ()) if s.qualified_name
    }
    _items_by_qname.update(_free_fns_by_qname)
    import_scope = import_scope if import_scope is not None else ImportScope(
        module_kind=MODULES_ARE_FILES,
    )
    crates = analyzer.in_tree_crates() if analyzer is not None else None
    in_file_globs = in_file_globs or {}
    # This file's methods by short name. ``local_symbols`` keeps one symbol
    # per short name, the last one declared, so with two of a name its entry
    # is a pick by declaration order (INV-hupis).
    _file_methods: dict[str, list[Symbol]] = {}
    for _fs in file_functions or ():
        if _fs.kind == "method":
            _file_methods.setdefault(_fs.name.rsplit("::", 1)[-1], []).append(_fs)
    _method_owner: dict[str, tuple[str, str]] = (
        getattr(analyzer, "_method_owner", None) or {}
    )
    # Paths this file writes that the analyzer followed to a module file and
    # the table cannot read by their head alone (``crate::db::f()``, a
    # receiver typed ``crate::db::Conn``): the dotted path before the item and
    # the files it reached here, added to the table as namespace bindings
    # when the file is walked (one file per path; ``super`` can reach two
    # from two inline modules, and then neither is recorded).
    _owner_paths: dict[str, set[str]] = {}

    def _follow(path: str, items: int, at: "tree_sitter.Node") -> bool:
        record = _rust_owner_namespace(
            path, items, file_path, _get_rust_mod_path(at, source), import_scope, crates,
        )
        if record is not None:
            _owner_paths.setdefault(record[0], set()).add(record[1])
        return record is not None

    def _origin_of_call(call: "tree_sitter.Node", budget: int) -> dict[str, Any] | None:
        """Where a receiver that is the result of ``call`` came from
        (``receiver_origin``): the call stated as a stub of it would state it,
        except its own receiver, which is stated as ``_link_receiver`` says.
        ``None`` past ``budget`` links, for a call whose own receiver nothing
        states, and for a projection of a ``Result`` / ``Option``
        (``.unwrap()``, ``.expect()``, ...): a wrapped value is not typed as
        what it wraps."""
        function = call.child_by_field_name("function")
        if budget < 1 or function is None:
            return None
        if function.type == "generic_function":
            function = next((
                c for c in function.children
                if c.type in ("identifier", "field_expression", "scoped_identifier")
            ), function)
        if function.type == "identifier":
            return call_origin(node_text(function, source))
        if function.type == "scoped_identifier":
            callee, full_scoped_name, _ = _rust_path_call(function, call, source)
            return call_origin(callee, qualifier=full_scoped_name.rpartition("::")[0] or None)
        field = function.child_by_field_name("field")
        value = function.child_by_field_name("value")
        if function.type != "field_expression" or field is None or value is None:
            return None
        callee = node_text(field, source)
        if callee in _RUST_RESULT_PROJECTORS:
            return None
        hint, inner = _link_receiver(value, call, budget)
        if hint is not None:
            return call_origin(callee, receiver_type_hint=hint, call_construct="method")
        return call_origin(callee, call_construct="method", receiver=inner) if inner else None

    def _link_receiver(
        value: "tree_sitter.Node", call: "tree_sitter.Node", budget: int,
    ) -> "tuple[str | None, dict[str, Any] | None]":
        """How an origin states the receiver ``value`` of a producing method
        call: ``(hint, None)``, ``(None, origin)`` or neither.

        A receiver that is a call's result (inline, or a local whose ``let``
        in force binds it to a call) is stated by its own origin, so the
        shared pass types every link from the callee's written return type
        by Rust's rules. The analyzer's type is stated only for a receiver
        whose type the source writes: ``self`` and a field chain from it, a
        parameter or a ``let x: T`` (and a field chain from one), a struct
        literal. Its other types come from call results read through the
        return-type registry, which unwraps ``Result`` / ``Option`` with no
        ``?`` written; such a hint inside an origin would type a wrapped value
        as what it wraps."""
        if value.type == "call_expression":
            return None, _origin_of_call(value, budget - 1)
        root = value
        while root.type == "field_expression" and root.child_by_field_name("value") is not None:
            root = root.child_by_field_name("value")
        written = root.type == "self"
        if root.type == "identifier":
            kind, bound = _rust_binding_in_force(node_text(root, source), root, source)
            if kind == _RUST_LET and root is value:
                bound = _rust_unwrapped_value(bound)
                if bound is not None and bound.type == "call_expression":
                    return None, _origin_of_call(bound, budget - 1)
            written = kind == _RUST_WRITTEN or (
                kind == _RUST_LET and bound is not None and bound.type == "struct_expression"
            )
        if not written:
            return None, None
        return _rust_method_receiver(
            value, call, source, analyzer,
            var_types.at(call) if var_types is not None else {},
            var_type_paths.at(call) if var_type_paths is not None else {},
            free_fn_return_type,
        ).hint, None

    def _origin_of_value(value: "tree_sitter.Node", budget: int) -> dict[str, Any] | None:
        """Where an untyped receiver ``value`` came from: an inline call, or a
        local whose ``let`` in force binds it to a call (through parentheses
        and ``&`` / ``&mut`` only; ``_rust_binding_in_force``)."""
        if value.type == "identifier":
            kind, bound = _rust_binding_in_force(node_text(value, source), value, source)
            bound = _rust_unwrapped_value(bound) if kind == _RUST_LET else None
            value = bound if bound is not None else value
        return _origin_of_call(value, budget) if value.type == "call_expression" else None

    def _origin_through_a_projection(
        value: "tree_sitter.Node", budget: int,
    ) -> dict[str, Any] | None:
        """Where a receiver came from when it is a MODULE function's result
        seen through a projection the source writes (``fs::read(p)?``,
        ``env::current_exe().unwrap()``), inline or as the ``let`` in force.

        ``_origin_of_value`` states no origin behind a projection, and for a
        type's associated function none is needed: the receiver is typed as
        that type (``File::create(p)?``). A module's function types nothing
        (``_rust_path_names_a_type``), so without this the receiver would
        state neither what it is nor where it came from, and the last
        resort would bind it by its name alone, a library's value included.
        Only that case: a bare call or a method call behind a projection is
        left with no origin, as before."""
        if value.type == "identifier":
            kind, bound = _rust_binding_in_force(node_text(value, source), value, source)
            if kind != _RUST_LET or bound is None:
                return None
            value = bound
        inner = _rust_strip_projections(value, source)
        if inner is value or inner.type != "call_expression":
            return None
        function = inner.child_by_field_name("function")
        path = function.child_by_field_name("path") if function is not None else None
        if (
            function is None or function.type != "scoped_identifier" or path is None
            or _rust_path_names_a_type(node_text(path, source))
        ):
            return None
        return _origin_of_call(inner, budget)

    _modules_declared: list[frozenset[str]] = []

    def _own_modules() -> frozenset[str]:
        """The modules this file declares (``mod m;``, ``mod m { .. }``), read
        once, on first need."""
        if not _modules_declared:
            _modules_declared.append(frozenset(
                node_text(name, source)
                for item in iter_tree(tree.root_node) if item.type == "mod_item"
                for name in (item.child_by_field_name("name"),) if name is not None
            ))
        return _modules_declared[0]

    for node in iter_tree(tree.root_node):
        # Detect trait implementations: impl Trait for Struct → implements edge
        if node.type == "impl_item":
            trait_node = node.child_by_field_name("trait")
            type_node = node.child_by_field_name("type")
            if trait_node and type_node:
                trait_name = _extract_base_type_name(trait_node, source)
                impl_type_name = _extract_base_type_name(type_node, source)
                if trait_name and impl_type_name:
                    # The LHS of ``impl X for Y`` (``X``) must resolve to a
                    # trait. Without this discipline, when a project also
                    # defines a non-trait symbol named ``X`` (e.g. a marker
                    # ``struct Clone;``), ``impl Clone for Y`` binds to the
                    # struct and emits a spurious confidence-0.95
                    # ``Y implements struct-X`` edge (WI-kahaz;
                    # ``linkers/inheritance.py`` applies the same Rust kind
                    # discipline, WI-zozuz).
                    #
                    # The kind-discipline guard alone is insufficient when
                    # both a trait and a struct of the same short name exist
                    # in different files (``trait Module`` in one crate,
                    # ``struct Module`` in another). The single-value
                    # ``global_symbols`` dict overwrites on registration
                    # order, so the canonical trait can be unreachable. The
                    # kind-segregated multi-value index populated by
                    # ``register_symbol`` sees every same-named candidate,
                    # picks the trait deterministically (same-file first,
                    # then by stable id), and returns None rather than a
                    # struct/enum when no trait exists (WI-milak / BUG-04).
                    def _lookup_trait(name: str) -> Optional["Symbol"]:
                        candidates = _trait_kind_index.get(name)
                        if candidates is None:
                            return None
                        traits = [c for c in candidates if c.kind == "trait"]
                        if not traits:
                            # Same-named non-trait candidates exist but no
                            # trait: don't fall back to a struct/enum
                            # (WI-kahaz).
                            return None
                        same_file = [t for t in traits if t.path == file_path]
                        if same_file:
                            return same_file[0]
                        return min(traits, key=lambda s: s.id)

                    trait_sym = _lookup_trait(trait_name)
                    # Fallback: for qualified names like module::Trait, try short name
                    if not trait_sym and "::" in trait_name:
                        short_trait = trait_name.rsplit("::", 1)[-1]
                        trait_sym = _lookup_trait(short_trait)
                    if (
                        trait_sym is None and span_index is not None
                        # An empty kind index (a caller that registered no
                        # symbol) cannot say the run declares no such trait.
                        and _trait_kind_index
                        and _rust_trait_is_outside(
                            trait_name, _aliases_at(use_aliases, node), crates,
                            _own_modules,
                        )
                    ):
                        # No trait of this name in the run (every declaration
                        # of every file is in the kind index by now), and the
                        # header names the standard library's or another
                        # crate's: the language, or code outside the tree,
                        # runs this block's methods on values of the type.
                        body = node.child_by_field_name("body")
                        for member in body.named_children if body is not None else ():
                            method_sym = (
                                symbol_declared_by(member, span_index)
                                if member.type == "function_item"
                                and _rust_takes_self(member) else None
                            )
                            if method_sym is not None:
                                _rust_mark_runs_with_type(method_sym, trait_name)
                    impl_sym = local_symbols.get(impl_type_name) or global_symbols.get(impl_type_name)
                    if trait_sym and impl_sym:
                        edges.append(Edge.create(
                            src=impl_sym.id,
                            dst=trait_sym.id,
                            edge_type="implements",
                            line=node.start_point[0] + 1,
                            evidence_type="trait_impl",
                            origin=PASS_ID,
                            origin_run_id=run_id,
                        ))
                    elif not trait_sym and impl_sym:
                        # Unresolved trait: definition not in analyzed files
                        # (e.g., tonic gRPC traits generated from .proto).
                        # Create a lower-confidence edge so the relationship
                        # is captured even when the trait source isn't available.
                        short_name = trait_name.rsplit("::", 1)[-1] if "::" in trait_name else trait_name
                        # Allow error-related traits through for error types
                        is_exempt = (
                            short_name in _ERROR_TRAIT_EXEMPTIONS
                            and _is_error_type_name(impl_type_name)
                        )
                        if short_name not in _RUST_STD_TRAIT_NAMES or is_exempt:
                            unresolved_id = make_symbol_id(
                                "rust", "unresolved", 0, 0, short_name, "trait",
                            )
                            edges.append(Edge.create(
                                src=impl_sym.id,
                                dst=unresolved_id,
                                edge_type="implements",
                                line=node.start_point[0] + 1,
                                evidence_type="trait_impl",
                                is_resolved=False,
                                # Confidence is explicit because trait_impl is
                                # single-valued in the derivation table (0.95),
                                # so it cannot express the lower reliability of an
                                # *unresolved* trait impl (WI-nurun).
                                confidence=0.70,
                                origin=PASS_ID,
                                origin_run_id=run_id,
                            ))

        # Detect use statements
        elif node.type == "use_declaration":
            # Extract the path being imported
            path_node = find_child_by_type(node, "scoped_identifier")
            if not path_node:
                path_node = find_child_by_type(node, "identifier")
            if not path_node:
                path_node = find_child_by_type(node, "use_wildcard")

            if path_node:
                import_paths = [node_text(path_node, source)]
            else:
                # A brace list (``use a::{b, c};``, a ``scoped_use_list``) or
                # an alias (``use a::b as c;``, a ``use_as_clause``) matches
                # none of the shapes above. The use-tree walker the alias map
                # uses expands every path it binds, at any depth, so each
                # gets its own imports edge (WI-silam). A top-level
                # ``use { a::b, c };`` is a bare ``use_list`` the walker does
                # not take as a node: its items are walked with no prefix,
                # rather than becoming one stand-in whose module slot is the
                # whole brace text.
                bindings: dict[str, str] = {}
                for child in node.named_children:
                    items = child.named_children if child.type == "use_list" else [child]
                    for item in items:
                        _use_tree_bindings(item, "", source, bindings)
                import_paths = list(dict.fromkeys(bindings.values()))
            emitted: set[str] = set()
            for import_path in import_paths:
                # A path into the tree imports the file it reaches rather
                # than a ``module`` placeholder finalize turns into a tier-3
                # external_symbol (WI-rilof).
                in_tree = (
                    analyzer.in_tree_crates().resolve(
                        str(file_path), import_path, _inline_mod_depth(node),
                    )
                    if analyzer is not None else None
                )
                if in_tree == str(file_path):
                    # A path into this file's own (inline) modules imports
                    # nothing from another file; no edge, rather than a
                    # self-import or an external ``module`` stub.
                    continue
                dst = (
                    make_file_id("rust", in_tree) if in_tree is not None
                    else f"rust:{import_path}:0-0:module:module"
                )
                if dst in emitted:
                    # ``use crate::m::{a, b};`` is one import of m.rs.
                    continue
                emitted.add(dst)
                edges.append(Edge.create(
                    src=file_id,
                    dst=dst,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    evidence_type="use_declaration",
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Detect function calls
        elif node.type == "call_expression":
            _use_aliases = _aliases_at(use_aliases, node)
            if var_types is not None:
                _var_types = var_types.at(node)
            if var_type_paths is not None:
                _var_type_paths = var_type_paths.at(node)
            # INV-bamij: a call in no function (a static / const initialiser, a
            # LazyLock closure, a top-level macro) is anchored on the file.
            current_function = (
                _get_enclosing_function(node, source, local_symbols, span_index)
                or file_anchor
            )
            if current_function is not None:
                func_node = _find_child_by_field(node, "function")
                if func_node:
                    # Unwrap generic_function (turbofish):
                    # x.collect::<Vec<i32>>() wraps a field_expression
                    # inside a generic_function node; similarly
                    # Foo::<T>::bar() wraps a scoped_identifier.
                    inner = func_node
                    if inner.type == "generic_function":
                        for child in inner.children:
                            if child.type in (
                                "identifier", "field_expression",
                                "scoped_identifier",
                            ):
                                inner = child
                                break
                    # Get the function name being called
                    is_method_call = False
                    full_scoped_name = None
                    _qual_by = resolved_by.QUALIFIED  # ``Self::`` makes it own_type
                    if inner.type == "identifier":
                        callee_name = node_text(inner, source)
                    elif inner.type == "field_expression":
                        # method call like foo.bar()
                        is_method_call = True
                        field_node = _find_child_by_field(inner, "field")
                        if field_node:
                            callee_name = node_text(field_node, source)
                        else:
                            callee_name = None
                    elif inner.type == "scoped_identifier":
                        # Qualified call like Foo::bar() or
                        # Foo::<T>::bar() (turbofish).
                        callee_name, full_scoped_name, _qual_by = _rust_path_call(
                            inner, node, source,
                        )
                    else:
                        callee_name = None

                    if callee_name:
                        resolved = False
                        # Every call this file's own evidence does not settle is REPORTED, with what
                        # the call site says about its target, and the shared pass decides
                        # (ADR-0064): ``qualifier`` the owner a path call names (``Conn::new``,
                        # ``db::connect``), ``receiver_hint`` the type a receiver is known to have.
                        # The type is also kept in ``field_receiver_type`` for the module slot of an
                        # external call (WI-dizag).
                        qualifier: str | None = None
                        followed = False
                        receiver_hint: str | None = None
                        receiver_node: "tree_sitter.Node | None" = None
                        field_receiver_type: str | None = None
                        _line = node.start_point[0] + 1

                        # Async spawn detection: tokio::spawn(task()),
                        # tokio::task::spawn(task()), rayon::spawn(task())
                        # Create a call edge to the spawned task, not to spawn itself.
                        # A spawned call or ``async { }`` block is walked on its own; a bare
                        # function name is the task: the item of the caller's own module, or,
                        # through the file's imports, the shared pass's to find.
                        if full_scoped_name in _SPAWN_FUNCTIONS:
                            args_node = _find_child_by_field(node, "arguments")
                            for arg_child in args_node.children if args_node else ():
                                if arg_child.type != "identifier":
                                    continue
                                ref_name = node_text(arg_child, source)
                                task = _rust_own_module_item(
                                    ref_name, node, source, _items_by_qname, in_file_globs,
                                )
                                if task is not None:
                                    edges.append(Edge.create(
                                        src=current_function.id,
                                        dst=task[0].id,
                                        edge_type="calls",
                                        line=_line,
                                        evidence_type="async_spawn",
                                        origin=PASS_ID,
                                        origin_run_id=run_id,
                                        resolved_by=task[1],
                                    ))
                                elif import_scope.named(ref_name) is not None:
                                    edges.append(make_unresolved_edge(
                                        "rust", current_function.id, ref_name, _line, PASS_ID, run_id,
                                    ))
                            # Don't resolve spawn itself as a callee
                            resolved = True

                        # The edges from here on are the call's own. A spawned task's, above,
                        # is reached through an argument, which the callee's name does not name.
                        _edges_before_call = len(edges)

                        # A PATH call, ``Type::f()`` / ``a::b::f()``. Bound here on two kinds of
                        # evidence only: this file declares the item the path spells (an ``impl``
                        # here of the type named here; ``Self::`` is the impl's own type), or the
                        # path is rooted where the module layout reads it (``crate`` / ``self`` /
                        # ``super`` / an in-tree crate) and the file it reaches declares the item.
                        # A path through a ``use`` or ``mod`` binding is the import table's, and the
                        # shared pass reads it (``qualifier``). Every bind carries
                        # ``receiver="qualified"``: the call site named the target's owner, which
                        # the receiver-blind magnet detector excludes (INV-fahub).
                        if not resolved and full_scoped_name and full_scoped_name != callee_name:
                            target = local_symbols.get(full_scoped_name)
                            _by = _qual_by
                            if target is None:
                                target = _rust_path_target(
                                    full_scoped_name, file_path, _get_rust_mod_path(node, source),
                                    import_scope, decls_by_path or {}, crates,
                                    node, source, _aliases_at(use_aliases, node).keys(),
                                )
                                _by = resolved_by.QUALIFIED
                            if target is not None:
                                edges.extend(_rust_call_or_construction(
                                    current_function, target, _line, _by, run_id,
                                    decls_by_path or {},
                                    {"call_construct": "function", "receiver": "qualified"},
                                    # The path's owner is the type itself: the
                                    # ``qualified`` mark says how it was found.
                                    {"call_construct": "constructor"},
                                ))
                                resolved = True
                            else:
                                qualifier = full_scoped_name.rpartition("::")[0]
                                # The path reaches a module file that does not
                                # declare the item (a ``pub use`` passes it on), or
                                # goes through a namespace binding further than the
                                # table reads: reported in the shared pass's terms.
                                followed = _follow(full_scoped_name, 2, node)

                        # A METHOD call on a receiver whose type is known: ``self`` and a
                        # ``self``-rooted field chain (the impl's type, the struct field
                        # registry), a typed local or parameter, a call whose return type is
                        # known. The type's method declared in THIS file binds; otherwise the
                        # type is the fact the call reports. A local or parameter whose type was
                        # written as a path (``db::Conn``) names a type of another module, so a
                        # same-named type of this file is not looked at.
                        if not resolved and is_method_call:
                            receiver_node = inner.child_by_field_name("value")
                            receiver = _rust_method_receiver(
                                receiver_node, node, source, analyzer, _var_types,
                                _var_type_paths, free_fn_return_type,
                            )
                            recv_type, receiver_hint = receiver.recv_type, receiver.hint
                            look_here, through_field = receiver.look_here, receiver.through_field
                            typed_by = receiver.typed_by
                            if receiver.field_type is not None:
                                field_receiver_type = receiver.field_type
                            if receiver.follow is not None:
                                _follow(receiver.follow, 1, node)
                            target = (
                                local_symbols.get(f"{recv_type.rsplit('::', 1)[-1]}::{callee_name}")
                                if recv_type and look_here else None
                            )
                            # A call on a value runs only what takes ``self``
                            # (``symbol_kinds.runs_on_a_value``).
                            if target is not None and not runs_on_a_value("rust", target.meta):
                                target = None
                            if target is not None:
                                edges.append(Edge.create(
                                    src=current_function.id,
                                    dst=target.id,
                                    edge_type="calls",
                                    line=_line,
                                    evidence_type="ast_call",
                                    origin=PASS_ID,
                                    origin_run_id=run_id,
                                    meta={
                                        "call_construct": "method",
                                        "receiver": "typed_field" if through_field else "typed_var",
                                    },
                                    resolved_by=typed_by,
                                ))
                                resolved = True

                        # ``recv.m()`` where every method of that name in the tree is one
                        # trait's (its declaration and its implementations, two or more of them
                        # in this file), on a receiver of no type or of a type no declaration of
                        # the tree is named after (a type parameter, ``backend: B``): the
                        # trait's own declaration is the one symbol that does not depend on
                        # which ``impl`` came last (INV-hupis). The name decided, and the mark
                        # says so. A receiver whose type the tree may declare is the shared
                        # pass's.
                        if not resolved and is_method_call and (
                            receiver_hint is None
                            or not any(
                                c.kind in _RUST_TYPE_KINDS for c in (kind_index or {}).get(
                                    receiver_hint.split("<", 1)[0].rsplit("::", 1)[-1], (),
                                )
                            )
                        ):
                            _local = local_symbols.get(callee_name)
                            _here = _file_methods.get(callee_name, [])
                            _owners_here = {_method_owner.get(m.id) for m in _here}
                            _owner = next(iter(_owners_here)) if len(_owners_here) == 1 else None
                            if (
                                _local is not None and _local.kind == "method"
                                and len(_here) > 1 and _owner is not None and _owner[0] == "trait"
                                and all(
                                    _method_owner.get(c.id) == _owner
                                    for c in (methods_by_short_name or {}).get(callee_name, [])
                                    if c.kind == "method"
                                )
                            ):
                                _declared = (kind_index or {}).get(f"{_owner[1]}::{callee_name}", [])
                                if len(_declared) == 1 and runs_on_a_value(
                                    "rust", _declared[0].meta,
                                ):
                                    edges.append(Edge.create(
                                        src=current_function.id,
                                        dst=_declared[0].id,
                                        edge_type="calls",
                                        line=_line,
                                        evidence_type="ast_call",
                                        origin=PASS_ID,
                                        origin_run_id=run_id,
                                        meta={"call_construct": "function"},
                                        resolved_by=resolved_by.NAME,
                                    ))
                                    resolved = True

                        # A BARE call ``f()`` reaches the item its own module declares (the
                        # inline ``mod`` path counts: INV-lopus); anything else it names through
                        # an import is the shared pass's.
                        if not resolved and inner.type == "identifier":
                            own = _rust_own_module_item(
                                callee_name, node, source, _items_by_qname, in_file_globs,
                            )
                            if own is not None:
                                edges.extend(_rust_call_or_construction(
                                    current_function, own[0], _line, own[1], run_id,
                                    decls_by_path or {},
                                    {"call_construct": "function"},
                                    {"call_construct": "constructor"},
                                ))
                                resolved = True

                        if not resolved:
                            module_hint, unresolved_name, ext_ref, has_explicit_binding = (
                                _rust_unresolved_slots(
                                    inner, source, full_scoped_name, callee_name, is_method_call,
                                    _use_aliases, _var_types, _var_type_paths, field_receiver_type,
                                    analyzer, free_fn_return_type,
                                )
                            )
                            if followed:
                                # ``m::f()`` through ``mod m;``, ``crate::f()``: the shared
                                # pass looks up the callee by its own name in the file the
                                # path reaches.
                                unresolved_name = callee_name
                            _bound_head = (
                                qualifier.split("::", 1)[0] if qualifier is not None
                                else callee_name if inner.type == "identifier" else None
                            )
                            _bound_in_tree = followed or (_bound_head is not None and (
                                import_scope.named(_bound_head) is not None
                                or import_scope.namespace(_bound_head) is not None
                            ))
                            if _bound_in_tree:
                                # The import table binds it to a file of this tree: no
                                # library module is named, whatever the ``use`` path spells
                                # (``crate_b::helper`` is a crate of this workspace), and the
                                # name is the one written here, which the table maps (``h3``
                                # of ``use crate::m::helper as h3``).
                                module_hint, ext_ref = "external", None
                                if qualifier is None:
                                    unresolved_name = callee_name
                            # The denylist exists because a generic-trait NAME on an untypable
                            # receiver (``x.clone()``, ``v.into()``) cannot be bound honestly,
                            # and emitting it blind floods the graph with edges. A receiver
                            # whose type the signature DECLARES (``sock: &UdpSocket`` ->
                            # ``std::net::UdpSocket``) is the evidence the denylist lacks:
                            # ``sock.send`` on it is the catalogued net_send sink, emitted with
                            # the type in the slot (INV-pamis). A named owner, or a receiver
                            # type, that is not provably a library's is a fact the shared pass
                            # can bind on, so the stub is emitted too. An owner that IS the
                            # library's (``Vec::new()``, ``Box::new(x)``: the prelude) gives
                            # the linker nothing, and the name stays withheld as before.
                            _stated = (
                                has_explicit_binding
                                or ext_ref is not None
                                or callee_name not in _RUST_GENERIC_TRAIT_METHODS
                                or (
                                    # ``select_by::SelectBy::new()`` after ``mod
                                    # select_by;``: the table binds the owner's head
                                    # to a file of the tree, whatever the path spells.
                                    qualifier is not None and (
                                        _bound_in_tree
                                        or not _rust_type_is_external(qualifier, _use_aliases, crates)
                                    )
                                )
                                or (
                                    receiver_hint is not None
                                    and not _rust_type_is_external(receiver_hint, _use_aliases, crates)
                                )
                            )
                            # A METHOD call that is withheld is still written, as a stub
                            # that waits for a type backend (``awaits_backend``): the
                            # backend knows the receiver, and its answer reaches the map
                            # only by completing a stub written at the callee's token.
                            # The pipeline removes every such stub no backend named, so
                            # with none the withheld name is withheld as before.
                            if _stated or is_method_call:
                                edges.append(make_unresolved_edge(
                                    "rust", current_function.id, unresolved_name,
                                    _line, PASS_ID, run_id,
                                    module_hint=module_hint,
                                    dst_ref=ext_ref,
                                    # Disclosure parity: stamp the construct so
                                    # ``verify_claims.untyped_receiver_sites`` can name this
                                    # site (INV-fibis).
                                    call_construct=("method" if is_method_call else None),
                                    qualifier=qualifier,
                                    receiver_type_hint=receiver_hint,
                                    awaits_backend=not _stated,
                                    # Where a receiver nothing above types came from:
                                    # the shared pass types it from the producing
                                    # call's declared return type.
                                    receiver_origin=(
                                        _origin_of_value(receiver_node, DEPTH_CAP)
                                        or _origin_through_a_projection(receiver_node, DEPTH_CAP)
                                        if receiver_hint is None and receiver_node is not None
                                        else None
                                    ),
                                ))

                        _rust_stamp_callee_token(edges, _edges_before_call, inner, source)

        # Detect calls inside macro bodies (tokio::select!, assert!, etc.).
        # Tree-sitter parses macro bodies as flat token_tree, not structured
        # AST, so call_expression nodes are never created.  We pattern-match
        # token sequences to extract likely calls.
        # A function VALUE -- ``Cmd { run: handler }``,
        # ``let f = handler``, ``static F: fn() = handler``, ``[a, b]``,
        # ``(a, 0)``, ``h = handler``, ``xs.iter().map(parse)``. Without this
        # arm only calls are recorded, so a function used as a value would look
        # dead (META-mino).
        elif (
            node.type in ("identifier", "scoped_identifier")
            and _is_rust_value_position(node)
        ):
            current_function = (
                _get_enclosing_function(node, source, local_symbols, span_index)
                or file_anchor
            )
            value_target = _rust_value_target(
                node, source, _caller_path, local_symbols, _free_fns_by_qname,
                _aliases_at(use_aliases, node), kind_index or {},
                analyzer.in_tree_crates() if analyzer is not None else None,
            )
            if value_target is not None and value_target[0].id != current_function.id:
                edges.append(Edge.create(
                    src=current_function.id,
                    dst=value_target[0].id,
                    edge_type="references",
                    line=node.start_point[0] + 1,
                    evidence_type="function_reference",
                    resolution_score=value_target[1],
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # A struct expression builds a value of its type: ``Point { x, y }``,
        # ``Self { .. }``, ``Shape::Circle { r }`` (the enum). An
        # ``instantiates`` edge onto the struct or enum, from the callable it
        # is written in (the file for a ``static`` / ``const`` initialiser).
        elif node.type == "struct_expression":
            named, built_by, unsettled = _rust_struct_expression_target(
                node, source, _caller_path, local_symbols, _items_by_qname,
                in_file_globs, import_scope, decls_by_path or {}, crates,
                _aliases_at(use_aliases, node).keys(),
            )
            built = (
                _rust_constructed_type(named, decls_by_path or {})
                if named is not None else None
            )
            head = unsettled.split("::", 1)[0]
            # Unsettled here, but the import table binds the name (or the
            # path's head) to a file of the tree: the shared pass's to look up.
            reported = bool(head) and (
                import_scope.named(head) is not None
                or import_scope.namespace(head) is not None
            )
            if built is not None or reported:
                current_function = (
                    _get_enclosing_function(node, source, local_symbols, span_index)
                    or file_anchor
                )
                if named is not None and built is not None:
                    edges.append(Edge.create(
                        src=current_function.id,
                        dst=built.id,
                        edge_type="instantiates",
                        line=node.start_point[0] + 1,
                        evidence_type="ast_new",
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        meta={"call_construct": "constructor"},
                        resolved_by=built_by,
                    ))
                    edges.extend(_rust_variant_reference(
                        current_function, named, built,
                        node.start_point[0] + 1, run_id,
                    ))
                else:
                    # The facts a call stub in the same position carries:
                    # the name and the qualifier as written.
                    edges.append(make_unresolved_edge(
                        "rust", current_function.id, unsettled.rpartition("::")[2],
                        node.start_point[0] + 1, PASS_ID, run_id,
                        call_construct="constructor",
                        qualifier=unsettled.rpartition("::")[0] or None,
                        instantiates=True,
                    ))

        elif node.type == "macro_invocation":
            # INV-bamij: a call in no function (a static / const initialiser, a
            # LazyLock closure, a top-level macro) is anchored on the file.
            current_function = (
                _get_enclosing_function(node, source, local_symbols, span_index)
                or file_anchor
            )
            if current_function is not None:
                tt = None
                for child in node.children:
                    if child.type == "token_tree":
                        tt = child
                        break
                if tt is not None:
                    for callee_name, call_line in _extract_macro_call_names(tt, source):
                        # Resolve Self:: to actual type
                        # ``Self::f`` names the impl's own type; ``T::f`` its
                        # owner; a bare name only the file's table.
                        _owner_by = (
                            resolved_by.OWN_TYPE if callee_name.startswith("Self::")
                            else resolved_by.QUALIFIED
                        )
                        if callee_name.startswith("Self::"):
                            impl_type = _get_impl_target(node, source)
                            if impl_type:
                                callee_name = f"{impl_type}::{callee_name[6:]}"
                        # Try qualified name first, then short name
                        target = local_symbols.get(callee_name)
                        _by = _owner_by if "::" in callee_name else resolved_by.SAME_FILE
                        if target is None and "::" in callee_name:
                            short = callee_name.rsplit("::", 1)[-1]
                            target = local_symbols.get(short)
                            _by = resolved_by.SAME_FILE
                        if target is None:
                            lr = resolver.lookup(callee_name, caller_path=_caller_path)
                            if lr.found and lr.symbol is not None:
                                target = lr.symbol
                                _by = _owner_by if "::" in callee_name else lr.resolved_by
                            elif refused_tie(lr):
                                # Several declarations hold the name and nothing
                                # chose one (WI-gizon): the call stays, unresolved.
                                edges.append(make_unresolved_edge(
                                    "rust", current_function.id, callee_name,
                                    call_line, PASS_ID, run_id,
                                    candidates=tie_candidates(lr),
                                ))
                        if target is not None:
                            # NO ``call_construct`` (WI-dapap). A ``macro_body``
                            # value would name the detector that found the site,
                            # not a construct. The real construct differs per site
                            # (``self.m()``, ``Self::f()``, ``f()``), and
                            # stamping it is not inert: a ``method`` stamp here
                            # enters ``unknown_receiver_scope``'s denominator,
                            # while the same call OUTSIDE a macro is stamped
                            # ``function``. Both are WI-pukip. A construction
                            # is the exception: whatever the site's spelling,
                            # the construct is a constructor, as it is outside
                            # a macro.
                            edges.extend(_rust_call_or_construction(
                                current_function, target, call_line, _by, run_id,
                                decls_by_path or {}, None, {"call_construct": "constructor"},
                            ))

    # Emit module_attr_ref edges for scoped attribute reads
    # on imported Rust paths (e.g. ``std::env::consts::OS``).  These
    # pair with the ``attributes:`` entries in io_primitives/rust.yaml
    # (``module: std::env, attributes: [consts]``); without them the
    # env_read chain for ``consts`` is inert on the tree-sitter path
    # (WI-vipur).  rust-analyzer's semantic backend has its own
    # resolver and does not need these.  ``std`` is injected as an implicit
    # import (Rust stdlib is in-scope without a ``use`` statement).
    attr_imports = dict(use_aliases)
    attr_imports.setdefault("std", "std")
    file_pseudo_symbol = Symbol(
        id=file_id,
        name=Path(file_path).name,
        kind="module",
        language="rust",
        path=str(file_path),
        span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
        origin=PASS_ID,
        origin_run_id=run_id,
        line_span=1,
    )
    emit_module_attribute_refs(
        tree.root_node,
        source,
        attr_imports,
        file_pseudo_symbol,
        "rust",
        edges,
        node_kinds=("scoped_identifier",),
        object_field_names=("path",),
        property_field_names=("name",),
        pass_id=PASS_ID,
        run_id=run_id,
        call_node_kinds=("call_expression",),
        call_function_field_names=("function",),
        scoped_path=True,
        # A `use` path and a return-type path are both scoped_identifiers,
        # but neither is an attribute read. A `use` already has an `imports`
        # edge, and reading it again would re-enter the uncatalogued-module
        # gate that deliberately excludes imports -- `use std::fs;` alone
        # would put `std` and `std.fs` on a zero-dependency crate's "could
        # not classify" list. `generic_type` catches a scoped path directly
        # under a generic; `scoped_type_identifier` catches the common
        # `std::io::Result<_>` shape (INV-pusin).
        skip_context_kinds=("scoped_type_identifier", "generic_type"),
        # `use_declaration` is matched by ANCESTRY, not in the proximate
        # tuple above: as a proximate context it would suppress only the
        # spelling whose path sits directly beneath it (`use std::fs;`).
        # The grammar wraps every other form -- `use std::io::{self,
        # Write};` in `scoped_use_list`, `use std::io::*;` in
        # `use_wildcard`, `use std::fs as f;` in `use_as_clause` (see
        # `_USE_FORMS` in tests/test_rust.py) -- and `use std::io::*;`
        # would put a BARE `std` on the uncatalogued list, which no
        # `module_completeness` entry can clear because nobody can audit the
        # whole standard library. The wrappers are not the invariant; the
        # invariant is that a path anywhere inside a `use` is an import
        # (INV-pusin).
        skip_ancestor_kinds=("use_declaration",),
        # INV-fafol: anchor each read to the callable that performs it, not to
        # the file. A source and a sink must share a caller to propagate.
        enclosing_symbols=list(local_symbols.values()),
    )

    for owner, reached in _owner_paths.items():
        if len(reached) == 1 and import_scope.namespace(owner) is None:
            import_scope.add_namespace(next(iter(reached)), owner)
    # A stub that only waits for a backend never stands where a statement
    # does. Two calls of one name on one line (``bytes.len() + term.len()``)
    # have one edge id, and of two edges with one id the pipeline keeps the
    # first: a waiting stub written first would replace the stated one, and
    # then be removed for want of a backend.
    stated = {edge.id for edge in edges if not (edge.meta or {}).get("awaits_backend")}
    edges[:] = [
        edge for edge in edges
        if edge.id not in stated or not (edge.meta or {}).get("awaits_backend")
    ]
    return edges


# Compiler-provided attributes that must never resolve to user-defined symbols.
# Covers: testing, conditional compilation, diagnostics, code-generation hints,
# derive macros, linking, FFI, documentation, async runtimes (tokio), and
# serialization (serde).  Proc-macro *crate* attributes (e.g. ``serde``,
# ``tokio``) are included because the crate re-exports only derive/attribute
# macros — a user function named ``serde`` is never the intended target.
_BUILTIN_RUST_ATTRIBUTES: frozenset[str] = frozenset({
    # Testing
    "test", "bench", "ignore", "should_panic",
    # Conditional compilation
    "cfg", "cfg_attr",
    # Derive
    "derive",
    # Diagnostics / lints
    "allow", "warn", "deny", "forbid", "deprecated", "must_use",
    # Code generation
    "inline", "cold", "no_mangle", "track_caller", "target_feature",
    "instruction_set",
    # Linking / FFI
    "link", "link_name", "link_section", "no_link", "export_name",
    "link_ordinal", "no_builtins", "repr", "used",
    # Documentation
    "doc",
    # Module / crate level
    "path", "no_std", "no_implicit_prelude", "macro_use", "macro_export",
    "crate_type", "no_main", "recursion_limit", "type_length_limit",
    # Proc-macro
    "proc_macro", "proc_macro_derive", "proc_macro_attribute",
    # Type system
    "non_exhaustive",
    # Runtime
    "panic_handler", "global_allocator", "windows_subsystem",
    # Common ecosystem proc-macro crate names (not user functions)
    "serde", "tokio", "async_trait", "tracing", "instrument",
})

# Generic trait method names that created false-positive in-degree when resolved
# by short name.  Without receiver type information, calls like `x.into()`
# or `v.push()` resolved to arbitrary concrete implementations (e.g.,
# one `StatusRow::into` absorbing every `.into()` in a crate).  An untyped
# call of one of these names emits no edge at all (no name lookup is made for
# any untyped call any more, ADR-0064); a typed or path call emits its stub.
#
# The set lives in ``hypergumbo_core.analyzer_disclosure`` and is imported
# here rather than declared here (INV-polad).  It is not only a resolution policy:
# ten of these names are methods ``io_primitives/rust.yaml`` declares as I/O
# SINKS (``UdpSocket.send``, ``io::Write.write``, ``TcpStream.read`` ...), so
# the same set decides what ``verify-claims`` must DISCLOSE it did not look at.
# A restated copy in core would be a second home for one fact, and the second
# home is the one that silently goes stale (LIVE.md rule 7).
_RUST_GENERIC_TRAIT_METHODS: frozenset[str] = SUPPRESSED_METHOD_NAMES["rust"]


# Traits that are normally blocklisted but should be allowed through when the
# implementing type is an error type.  Error types commonly implement Display
# (for user-facing messages), From (for error conversion chains), Error (the
# std::error::Error trait itself), and Default.  These impls are architecturally
# meaningful: they define how errors compose and propagate.
_ERROR_TRAIT_EXEMPTIONS: frozenset[str] = frozenset({
    "Display", "From", "Error", "Default",
})


def _is_error_type_name(name: str) -> bool:
    """Check if a type name suggests an error type.

    Heuristic: the name ends with ``Error`` or ``Err`` (e.g. ``ParseError``,
    ``MyErr``).  This covers the overwhelming majority of Rust error types
    without requiring trait resolution.
    """
    return name.endswith("Error") or name.endswith("Err")


# Standard library trait names that should NOT generate unresolved implements
# edges.  These are ubiquitous auto-derived or manually-impl'd traits whose
# definitions are in std/core and won't be in the project's symbol registry.
# Creating unresolved edges for them would be pure noise — a developer never
# needs to know "MyStruct implements Clone" in the call graph.
#
# Exception: traits in _ERROR_TRAIT_EXEMPTIONS are allowed through when the
# implementing type is an error type (see _is_error_type_name).
_RUST_STD_TRAIT_NAMES: frozenset[str] = frozenset({
    # core::marker
    "Copy", "Send", "Sync", "Sized", "Unpin",
    # core::clone
    "Clone",
    # core::cmp
    "PartialEq", "Eq", "PartialOrd", "Ord",
    # core::fmt
    "Debug", "Display",
    # core::hash
    "Hash",
    # core::default
    "Default",
    # core::convert
    "From", "Into", "TryFrom", "TryInto", "AsRef", "AsMut",
    # core::ops
    "Deref", "DerefMut", "Drop", "Add", "Sub", "Mul", "Div", "Rem",
    "Neg", "Not", "BitAnd", "BitOr", "BitXor", "Shl", "Shr",
    "Index", "IndexMut", "Fn", "FnMut", "FnOnce",
    "AddAssign", "SubAssign", "MulAssign", "DivAssign",
    # core::iter
    "Iterator", "IntoIterator", "FromIterator", "ExactSizeIterator",
    "DoubleEndedIterator",
    # core::future
    "Future",
    # std::io
    "Read", "Write", "Seek", "BufRead",
    # std::error
    "Error",
    # serde (extremely common, not architectural)
    "Serialize", "Deserialize", "Serializer", "Deserializer",
    # std::string
    "ToString",
    # std::borrow
    "Borrow", "BorrowMut", "ToOwned",
})


#: The ``core::ops`` and ``core::cmp`` traits whose methods the language calls
#: for an operator expression on a value (``a + b``, ``a[i]``, ``*a``, ``a ==
#: b``, ``a < b``, ``f(x)`` on a value): ``runs_with_type="operator"``. A
#: language fact, read off the trait an ``impl`` header names (``Drop``, also in
#: ``core::ops``, is the destructor and is read on its own).
_RUST_OPERATOR_TRAITS: frozenset[str] = frozenset({
    "Add", "Sub", "Mul", "Div", "Rem", "Neg", "Not",
    "BitAnd", "BitOr", "BitXor", "Shl", "Shr",
    "AddAssign", "SubAssign", "MulAssign", "DivAssign", "RemAssign",
    "BitAndAssign", "BitOrAssign", "BitXorAssign", "ShlAssign", "ShrAssign",
    "Index", "IndexMut", "Deref", "DerefMut",
    "Fn", "FnMut", "FnOnce",
    "PartialEq", "Eq", "PartialOrd", "Ord",
})

#: The ``core::convert`` traits whose methods run for a conversion of a value
#: (``T::from(x)``, ``x.into()``, ``x.as_ref()``):
#: ``runs_with_type="conversion"``.
_RUST_CONVERSION_TRAITS: frozenset[str] = frozenset({
    "From", "Into", "TryFrom", "TryInto", "AsRef", "AsMut",
})


#: The traits of the standard library (``core``, ``alloc``, ``std``) by short
#: name: the operator and conversion families, the std names of
#: ``_RUST_STD_TRAIT_NAMES`` (which also lists serde's, not std), and the std
#: traits neither lists. A language fact: an ``impl`` header naming one of
#: these, in a run that declares no trait of the name, implements the
#: library's trait (``_rust_trait_is_outside``).
_RUST_STD_LIBRARY_TRAITS: frozenset[str] = (
    (_RUST_STD_TRAIT_NAMES - {"Serialize", "Deserialize", "Serializer", "Deserializer"})
    | _RUST_OPERATOR_TRAITS
    | _RUST_CONVERSION_TRAITS
    | frozenset({
        # core::fmt
        "Write", "Pointer", "Binary", "Octal", "LowerHex", "UpperHex",
        "LowerExp", "UpperExp",
        # core::str, core::iter
        "FromStr", "Extend", "Sum", "Product", "FusedIterator",
        # core::hash, core::any, core::ops
        "Hasher", "BuildHasher", "Any", "RangeBounds",
        # core::future, alloc::task, std::process, std::panic, std::net
        "IntoFuture", "Wake", "Termination", "UnwindSafe", "RefUnwindSafe",
        "ToSocketAddrs",
    })
)


def _rust_trait_is_outside(
    trait_text: str,
    use_aliases: dict[str, str],
    crates: "_InTreeCrates | None",
    own_modules: "Callable[[], frozenset[str]]",
) -> bool:
    """Positive evidence that the trait an ``impl`` header names is declared
    outside the tree. The caller has already found no trait of the name among
    the run's declarations; that absence alone proves nothing (a file the
    run did not parse, a trait a ``macro_rules!`` declares), so one of two
    facts is required:

    - the short name is a standard-library trait
      (``_RUST_STD_LIBRARY_TRAITS``) and a qualified path is not rooted in
      the tree (``crate::`` / ``self::`` / ``super::``); or
    - the path's first segment, or the ``use`` path its bare name is bound
      by in this file, starts at a crate that is not one of the tree's
      (``_InTreeCrates.by_name``), nor ``crate`` / ``self`` / ``super``, nor
      a module this file declares (``own_modules``):
      ``impl hyper::body::Body``, ``use tower::Service; impl Service``.

    A bare name no ``use`` binds and that is no std trait (one a glob or a
    prelude brings in) is not evidence, and neither is anything when the run
    has no crate layout to read.
    """
    path = trait_text.split("<", 1)[0].strip()
    rooted_in_tree = ("crate", "self", "super", "Self")

    def foreign(text: str) -> bool:
        head = text.lstrip(":").split("::", 1)[0]
        return (
            crates is not None
            and head not in rooted_in_tree
            and head not in crates.by_name
            and head not in own_modules()
        )

    if "::" not in path:
        if path in _RUST_STD_LIBRARY_TRAITS:
            return True
        imported = use_aliases.get(path)
        return imported is not None and "::" in imported and foreign(imported)
    if path.lstrip(":").split("::", 1)[0] in rooted_in_tree:
        return False
    return path.rsplit("::", 1)[-1] in _RUST_STD_LIBRARY_TRAITS or foreign(path)


def _rust_signature_meta(
    signature: "tree_sitter.Node", source: bytes,
) -> dict[str, object] | None:
    """The meta of a trait's function signature (``fn f(&self) -> T;``): its
    written ``return_type``, and ``static`` when it takes no ``self``, as the
    ``function_item`` arm writes them for a method with a body."""
    meta: dict[str, object] = {}
    written = _rust_written_return_type(signature, source)
    if written is not None:
        meta["return_type"] = written
    if not _rust_takes_self(signature):
        meta["static"] = True
    return meta or None


def _rust_takes_self(function: "tree_sitter.Node") -> bool:
    """Whether ``function`` takes its receiver: a ``self`` parameter in any
    form (``self``, ``&self``, ``&mut self``, ``mut self``, ``&'a self``, which
    tree-sitter-rust parses as a ``self_parameter``, or the typed
    ``self: Pin<&mut Self>`` / ``self: Box<Self>``, a ``parameter`` whose
    pattern is ``self``).

    A trait function without one (``Default::default``, ``From::from``,
    ``FromStr::from_str``) builds a value instead of running on one, so the
    type being constructed somewhere is no evidence that it runs.
    """
    params = function.child_by_field_name("parameters")
    for param in params.named_children if params is not None else ():
        if param.type == "self_parameter":
            return True
        pattern = param.child_by_field_name("pattern") if param.type == "parameter" else None
        if pattern is not None and pattern.type == "self":
            return True
    return False


def _rust_mark_runs_with_type(method: Symbol, trait: str) -> None:
    """Record on ``method`` that the language runs it on values of its type.

    ``method`` takes ``self`` and is declared in ``impl <trait> for <Type>``,
    a trait the caller showed is declared outside the tree
    (``_rust_trait_is_outside``), so the language or code outside the tree
    calls it: the destructor (``Drop``), an operator, a conversion, or any
    other trait's method (``Debug::fmt``, ``Iterator::next``,
    ``tower::Service::call``). The value is chosen by the trait the header
    names, never by the method's own name, and is written as a literal at each
    write so the meta-key gates can read it.
    """
    short = trait.rsplit("::", 1)[-1]
    if short == "Drop":
        method.meta = {**(method.meta or {}), "runs_with_type": "destructor"}
    elif short in _RUST_OPERATOR_TRAITS:
        method.meta = {**(method.meta or {}), "runs_with_type": "operator"}
    elif short in _RUST_CONVERSION_TRAITS:
        method.meta = {**(method.meta or {}), "runs_with_type": "conversion"}
    else:
        method.meta = {**(method.meta or {}), "runs_with_type": "trait_impl"}


def _extract_attribute_edges(
    symbols: list[Symbol],
    global_symbols: dict[str, Symbol],
    run_id: str,
) -> list[Edge]:
    """Extract decorated_by edges from Rust attribute metadata.

    Creates edges from symbols to their attributes. For example,
    ``#[my_macro]`` on a function creates a ``decorated_by`` edge from the
    function to the macro symbol (if resolvable).

    Built-in compiler attributes (``test``, ``cfg``, ``derive``, ``inline``,
    ``allow``, ``must_use``, …) are **never** resolved against
    ``global_symbols``.  Without this guard, a user-defined function named
    ``test`` would be incorrectly linked to every ``#[test]`` annotation in the
    crate — a common false-positive in test-heavy codebases (WI-votaj).

    Args:
        symbols: All symbols extracted from the codebase.
        global_symbols: Map of symbol names to Symbol objects for resolution.
        run_id: The current analysis run execution ID for provenance.

    Returns:
        List of decorated_by edges.
    """
    edges: list[Edge] = []

    for sym in symbols:
        if sym.meta is None:
            continue

        annotations = sym.meta.get("annotations")
        if not annotations or not isinstance(annotations, list):
            continue

        for annotation in annotations:
            if not isinstance(annotation, dict):  # pragma: no cover
                continue

            attr_name = annotation.get("name")
            if not attr_name or not isinstance(attr_name, str):  # pragma: no cover
                continue

            # Built-in attributes must never resolve to user symbols.
            # Skip entirely — they have no user-space definition, and even
            # unresolved edges create noise (``derive`` alone would collect
            # an in-edge from every derived type).
            # For qualified names like "tracing::instrument", check both
            # the full name and the crate name (first path component).
            if attr_name in _BUILTIN_RUST_ATTRIBUTES:
                continue
            if "::" in attr_name:
                crate_name = attr_name.split("::", 1)[0]
                if crate_name in _BUILTIN_RUST_ATTRIBUTES:
                    continue

            # Try to resolve the attribute to a symbol
            # For qualified names like "actix_web::get", try both full and short name
            attr_sym = global_symbols.get(attr_name)
            if not attr_sym and "::" in attr_name:
                short_name = attr_name.rsplit("::", 1)[-1]
                attr_sym = global_symbols.get(short_name)

            line = sym.span.start_line if sym.span else 0

            if attr_sym:
                # Resolved attribute
                edge = Edge.create(
                    src=sym.id,
                    dst=attr_sym.id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="ast_attribute",
                )
                edges.append(edge)
            else:
                # Unresolved attribute - create unresolved edge
                # Minted: a qualified attribute (``rustfmt::skip``) folds its
                # ``::`` to ``..`` in the name slot (ADR-0036 Ruling 1).
                dst_id = make_symbol_id(
                    "rust", "unresolved", 0, 0, attr_name, "unresolved",
                )
                edge = Edge.create(
                    src=sym.id,
                    dst=dst_id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="ast_attribute",
                )
                edges.append(edge)

    return edges


class _RustPass1State(NamedTuple):
    """The run tables Pass 1 adds to (``RustAnalyzer``), one worker's share."""

    seen_files: dict[str, Path]
    method_owner: dict[str, tuple[str, str]]
    free_fn_return: dict[str, str]
    use_bindings: dict[str, list[tuple[str, str, str, tuple[str, ...]]]]


class RustAnalyzer(TreeSitterAnalyzer):
    """Rust language analyzer using tree-sitter-rust."""

    lang = "rust"
    file_patterns: ClassVar[list[str]] = ["*.rs"]
    grammar_module = "tree_sitter_rust"
    # WI-rilof: the files the symbol pass saw this run (keyed by run id, as
    # the analyzer instance outlives a run) and the crate layout built from
    # them for ``use`` resolution.
    _seen_files: "tuple[str | None, dict[str, Path]] | None" = None
    _crates: "_InTreeCrates | None" = None
    # INV-hupis: who declares each method seen this run (``_rust_declaring_owner``),
    # and each free function's declared return type, both by symbol id; reset
    # with ``_seen_files``.
    _method_owner: "dict[str, tuple[str, str]] | None" = None
    _free_fn_return: "dict[str, str] | None" = None
    # ADR-0064: each file's import table, filled by the edge pass and handed
    # to the linkers in ``AnalysisResult.import_scopes``; reset with
    # ``_seen_files``.
    _import_scopes: "dict[str, ImportScope] | None" = None
    # Every file's ``use`` / ``mod`` bindings (``_rust_use_bindings``), read
    # in the symbol pass: a file's table asks what another file passes on.
    _use_bindings: "dict[str, list[tuple[str, str, str, tuple[str, ...]]]] | None" = None

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base two-pass analysis, with every file's import table
        (``_rust_import_scope``) in the result: a file with no ``use`` has an
        empty one, which still tells the linkers that this file's calls are
        reported for the shared pass to resolve."""
        self._fresh_run_state()
        self._file_meta = {}
        try:
            result = super().analyze(repo_root, max_files)
        finally:
            self._file_meta = None
        result.import_scopes = dict(self._import_scopes or {})
        return result

    # -- Forked workers ------------------------------------------------------
    #
    # Pass 1 of a file only adds to the run's tables (the files seen, each
    # method's declaring owner, each free function's return type, each
    # file's ``use`` bindings), so it may run in forked workers whose tables
    # merge in file order. Pass 2 of a file writes the file's import table
    # and may mark methods of the file ``runs_with_type``
    # (``_rust_mark_runs_with_type``): both come back as the file's effects.

    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads the run's state from ``self`` as Pass 1 left it. Pass 2 may
    #: run in forked workers.
    declares_pass2_facts: ClassVar[bool] = True
    #: Per symbol id, the ``meta`` Pass 2 gave a symbol of its own file,
    #: applied to the run's symbols in ``post_process``; live in ``analyze``.
    _file_meta: "dict[str, dict[str, Any]] | None" = None

    def _fresh_run_state(self) -> "_RustPass1State":
        """Empty run tables on ``self``, adopted by the run of the first file
        Pass 1 reads (``extract_symbols_from_file``)."""
        state = _RustPass1State({}, {}, {}, {})
        self._seen_files = (None, state.seen_files)
        self._crates = None
        self._method_owner = state.method_owner
        self._free_fn_return = state.free_fn_return
        self._use_bindings = state.use_bindings
        self._import_scopes = {}
        return state

    def fresh_pass1_state(self) -> "_RustPass1State":
        return self._fresh_run_state()

    def merge_pass1_state(self, state: "_RustPass1State") -> None:
        assert self._seen_files is not None
        self._seen_files[1].update(state.seen_files)
        self._crates = None  # built again from every file seen
        assert self._method_owner is not None and self._free_fn_return is not None
        assert self._use_bindings is not None
        self._method_owner.update(state.method_owner)
        self._free_fn_return.update(state.free_fn_return)
        self._use_bindings.update(state.use_bindings)


    def extract_file_edges(
        self, facts: Any, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> "tuple[list[Edge], tuple[str, ImportScope | None, dict[str, dict[str, Any]]]]":
        own = list(self._current_file_symbols or ())
        before = [dict(symbol.meta) if symbol.meta is not None else None for symbol in own]
        edges = self.extract_edges_from_file(
            tree, source, file_path, rel_path, local_symbols, global_symbols,
            run, import_aliases, resolver,
        )
        changed: dict[str, dict[str, Any]] = {
            symbol.id: dict(symbol.meta or {})
            for symbol, meta in zip(own, before, strict=True) if symbol.meta != meta
        }
        scope = (self._import_scopes or {}).get(rel_path)
        return edges, (rel_path, scope, changed)

    def merge_file_effects(
        self, facts: Any,
        effects: "tuple[str, ImportScope | None, dict[str, dict[str, Any]]]",
    ) -> None:
        rel_path, scope, changed = effects
        if self._import_scopes is not None and scope is not None:
            self._import_scopes[rel_path] = scope
        if self._file_meta is not None:
            self._file_meta.update(changed)

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract functions, structs, enums, traits from a Rust file."""
        if self._seen_files is None or self._seen_files[0] not in (None, run.execution_id):
            # A file read outside this run's ``analyze``: tables of its own.
            self._fresh_run_state()
        assert self._seen_files is not None
        if self._seen_files[0] is None:
            # Tables set up for this run (``_fresh_run_state``): adopt them.
            self._seen_files = (run.execution_id, self._seen_files[1])
        self._seen_files[1][rel_path] = file_path
        owners = self._method_owner if self._method_owner is not None else {}
        self._method_owner = owners
        returns = self._free_fn_return if self._free_fn_return is not None else {}
        self._free_fn_return = returns
        analysis = _extract_symbols_from_file(tree, source, rel_path, run.execution_id)
        if self._use_bindings is not None:
            self._use_bindings[rel_path] = list(_rust_use_bindings(tree.root_node, source))
        # A free function's declared return type, read from its home (the
        # file's ``method_return_types``, keyed by bare name) and kept by
        # symbol id. Two functions of one name in a file share the key, so
        # neither is recorded.
        free_fns: dict[str, list[Symbol]] = {}
        for symbol in analysis.symbols:
            if symbol.kind == "function":
                free_fns.setdefault(symbol.name, []).append(symbol)
        for name, declared in free_fns.items():
            if len(declared) == 1 and name in analysis.method_return_types:
                returns[declared[0].id] = analysis.method_return_types[name]
        # Who declares each method, for the short-name fallback of the edge
        # pass: it must tell a trait and its implementations (one method)
        # from two types that share a spelling, across files (INV-hupis).
        for symbol in analysis.symbols:
            declaration = analysis.node_for_symbol.get(symbol.id)
            if symbol.kind == "method" and declaration is not None:
                owner = _rust_declaring_owner(declaration, source)
                if owner is not None:
                    owners[symbol.id] = owner
        return analysis

    def in_tree_crates(self) -> _InTreeCrates:
        """This run's crate layout, built on first use in the edge pass, when
        the symbol pass has seen every file (WI-rilof)."""
        if self._crates is None:
            self._crates = _InTreeCrates(
                self._seen_files[1] if self._seen_files is not None else {}
            )
        return self._crates

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract Rust use statement aliases for disambiguation."""
        return _extract_use_aliases(tree, source)

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict,
    ) -> None:
        """Register symbol globally by qualified name.

        Does NOT register by short name for ``::``-qualified symbols
        (e.g., ``Diff::compute``). The suffix index in ``NameResolver``
        handles ``"compute"`` → ``"Diff::compute"`` lookups. Registering
        the short name would cause false exact matches when multiple types
        share a method name (the last one registered would win the key).

        Also populates a kind-segregated multi-value index
        (``_kind_index_cache``) so the impl_item handler can disambiguate
        ``trait Foo`` from ``struct Foo`` when both register under the
        same short name (BUG-04 / WI-milak).  Without this side index
        the single-value dict overwrite races on insertion order — the
        survivor wins, the loser is silently dropped, and ``impl Foo
        for Bar`` can miss the canonical trait (binding the struct, or,
        under the trait-kind guard, a manufactured unresolved-trait id).
        The cache is keyed on ``global_symbols``
        identity to auto-invalidate between ``analyze()`` runs (matches
        the ``_run_index_cache`` pattern below).
        """
        global_symbols[symbol.name] = symbol
        cache = getattr(self, "_kind_index_cache", None)
        if cache is None or cache[0] is not global_symbols:
            # Annotate the empty kind-index and assign the tuple directly to the
            # attribute so mypy can infer _kind_index_cache's type (the `cache`
            # local is Any, coming from getattr).
            kind_index: dict[str, list[Symbol]] = {}
            self._kind_index_cache = (global_symbols, kind_index)
            cache = self._kind_index_cache
        cache[1].setdefault(symbol.name, []).append(symbol)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and use edges from a Rust file."""
        # Pull the kind-segregated multi-value index populated by
        # register_symbol so the impl_item handler can prefer
        # ``trait Foo`` over ``struct Foo`` when both share a short name
        # (WI-milak / BUG-04). Empty-fallback for synthetic callers that
        # bypass register_symbol; with an empty index the impl_item
        # handler finds no trait and emits the unresolved-trait edge.
        kind_cache = getattr(self, "_kind_index_cache", None)
        if kind_cache is not None and kind_cache[0] is global_symbols:
            kind_index = kind_cache[1]
        else:
            kind_index = {}

        # Two run-wide indexes, built once per analyze() call (keyed on
        # global_symbols identity): every method and free function by short
        # name, foreign (``extern``-block) declarations left out, which say
        # whether all methods of a name are one trait's (INV-hupis); and
        # every declaration by (file, qualified name), where a path call
        # rooted at ``crate`` / ``self`` / ``super`` finds its item.
        cache = getattr(self, "_run_index_cache", None)
        if cache is None or cache[0] is not global_symbols:
            global_methods: dict[str, list[Symbol]] = {}
            for sym in global_symbols.values():
                if sym.meta and "ffi_import" in sym.meta:
                    continue
                if sym.kind in ("method", "function"):
                    short = sym.name.split("::")[-1] if "::" in sym.name else sym.name
                    global_methods.setdefault(short, []).append(sym)
            decls: dict[tuple[str, str], list[Symbol]] = {}
            for same_named in kind_index.values():
                for sym in same_named:
                    if sym.path and sym.qualified_name:
                        decls.setdefault((sym.path, sym.qualified_name), []).append(sym)
            self._run_index_cache = (global_symbols, global_methods, decls)
            cache = self._run_index_cache
        _, global_methods, decls = cache

        # Build span index from EVERY declaration of this file (INV-midag).
        # local_symbols (symbol_by_name) loses entries when short names
        # collide -- free function "caller" is overwritten by method
        # "Foo::caller". The global registry has the same defect one level
        # up: it is keyed by QUALIFIED name, which two
        # ``impl IntoIterator for AttributeSet`` / ``for &AttributeSet``
        # blocks share, so one ``AttributeSet::into_iter`` would vanish and
        # its calls fall back to the name lookup. ``file_symbols`` is the
        # per-file list itself.
        file_syms = [
            s for s in self.file_symbols(local_symbols)
            if s.path == rel_path and s.kind in ("function", "method")
        ]
        span_idx = symbols_at(file_syms)

        # Pre-compute the per-function var_types from let bindings
        # and parameter declarations, consulting the cross-file
        # method-return-type registry for chained method calls. The
        # registry comes from base.py's Pass-1 aggregation step
        # (TreeSitterAnalyzer.analyze §4c).
        method_return_type_registry = getattr(
            self, "_method_return_type_registry", {},
        )
        seen_bindings = self._use_bindings or {}
        free_fn_return_type = _rust_free_fn_return_types(
            rel_path, file_syms, import_aliases, kind_index, self.in_tree_crates(),
            self._free_fn_return or {},
            lambda file: seen_bindings.get(file, []),
        )
        var_types = _extract_var_types_rust(
            tree.root_node, source, method_return_type_registry,
            free_fn_return_type,
        )
        # A ``use`` in a block holds in that block only: the edge walk reads
        # the aliases a node sees, not one table for the file.
        scoped_aliases = _rust_scoped_use_aliases(tree, source, import_aliases)
        var_type_paths = _extract_qualified_var_type_paths(
            tree.root_node, source, scoped_aliases,
        )

        # This file's import table, kept for the run's result (``analyze``),
        # and the wildcards that open a module of this same file.
        use_bindings = seen_bindings.get(rel_path) or list(
            _rust_use_bindings(tree.root_node, source),
        )
        import_scope = _rust_import_scope(
            use_bindings, rel_path, self.in_tree_crates(),
            lambda file: seen_bindings.get(file, []),
            lambda file, name: any(s.path == file for s in kind_index.get(name, ())),
        )
        if self._import_scopes is not None:
            self._import_scopes[rel_path] = import_scope
        return _extract_edges_from_file(
            tree, source, rel_path,
            local_symbols, global_symbols,
            run.execution_id, resolver, scoped_aliases,
            methods_by_short_name=global_methods,
            span_index=span_idx,
            field_type_registry=self._field_type_registry,
            analyzer=self,
            kind_index=kind_index,
            var_types=var_types,
            var_type_paths=var_type_paths,
            file_functions=file_syms,
            free_fn_return_type=free_fn_return_type,
            import_scope=import_scope,
            decls_by_path=decls,
            file_structs=[
                s for s in self.file_symbols(local_symbols)
                if s.path == rel_path and s.kind == "struct"
            ],
            in_file_globs=_rust_in_file_globs(use_bindings, rel_path, self.in_tree_crates()),
        )

    def extract_usage_contexts_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        symbol_by_name: dict[str, Symbol],
    ) -> list[UsageContext]:
        """Extract Axum route usage contexts from a Rust file."""
        return _extract_axum_usage_contexts(
            tree.root_node, source, file_path, symbol_by_name,
        )

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list[UsageContext],
        run: "AnalysisRun",
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Give the run's symbols the ``meta`` Pass 2 gave them (it runs in
        a forked worker on a copy), then extract decorated_by edges from
        attribute metadata."""
        file_meta = self._file_meta or {}
        for sym in symbols if file_meta else ():
            if sym.id in file_meta:
                sym.meta = file_meta[sym.id]
        # Build global symbols map for attribute resolution
        global_symbols: dict[str, Symbol] = {}
        for sym in symbols:
            global_symbols[sym.name] = sym
            short_name = sym.name.split("::")[-1] if "::" in sym.name else sym.name
            global_symbols[short_name] = sym

        attribute_edges = _extract_attribute_edges(symbols, global_symbols, run.execution_id)
        edges.extend(attribute_edges)
        return symbols, edges, usage_contexts


_analyzer = RustAnalyzer()


def is_rust_tree_sitter_available() -> bool:
    """Check if tree-sitter with Rust grammar is available."""
    return _analyzer._check_grammar_available()


# One of two rust backends (WI-juzig). Per ADR-0057 §10 (WI-hohuh), its
# records pair with the SCIP arm's by the last ``::`` segment of the name —
# this analyzer qualifies a method by its impl target (``CoreDns::process_message``)
# where rust-analyzer emits the bare descriptor name — over the ITEM span it
# emits for every declaration. The separator is the taxonomy's declared one,
# not a literal, so the registry assumes no language's spelling.
@register_analyzer(
    "rust",
    backend="tree-sitter",
    merge=MergeAnchor(
        name_key=last_segment(QUALIFIED_NAME_SEPARATORS["rust"]),
        span_role=SPAN_ROLE_ITEM,
        # Nothing to declare: every tracked attribute's default is absent
        # (INV-kubup), so each record says for itself whether this
        # producer observed it. The declaration stays for a future field
        # whose type cannot (ADR-0057 §10).
        observes=(),
    ),
)
def analyze_rust(repo_root: Path) -> AnalysisResult:
    """Analyze Rust files in a repository."""
    return _analyzer.analyze(repo_root)
