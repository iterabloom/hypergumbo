# SPDX-License-Identifier: AGPL-3.0-or-later
"""JavaScript/TypeScript/Svelte/Vue analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse JS/TS/Svelte/Vue files and
extract:
- Function and class declarations (symbols), plus anonymous callbacks and
  IIFEs so a handler passed inline is still a node. A function value bound
  to an object-literal key, identifier or string (``{ k: function () {} }``,
  ``{ j: (b) => b }``), is a ``function`` named after its key, and an
  anonymous default-export function (``export default function () {}``,
  ``export default (r) => r``) is a ``function`` named ``default``, the name
  a default import of its file binds (``_bound_function_symbol``)
- Class members as kind ``method``, ``getter`` or ``setter``
  (``jsts_method_kind`` reads the ``get`` / ``set`` keyword)
- Route markers (Express-style registrations with an external handler,
  React Router ``<Route>`` and ``createBrowserRouter``-family route configs)
  as kind ``function`` carrying ``meta.framework_role``; an inline Express
  handler is instead a plain ``function`` symbol with ``meta.route_path`` /
  ``meta.http_method`` and no ``framework_role``
- TypeScript-only declarations as their own kinds: ``interface``, ``type``,
  ``enum``, and the members of interfaces and enums
- stable_ids over the FULL scope chain (``_jsts_scope``: classes, TypeScript
  namespaces/modules, named functions, methods by their key in any form
  (identifier, string, number, computed or private), class fields by their
  key, ``static {}`` blocks (``JSTS_STATIC_BLOCK_LABEL``), every variable
  declarator that binds a single identifier, and the identifier property key
  that holds an object literal or a callable; INV-fabih), so two ``class Inner`` in two
  namespaces or functions get distinct ids and deleting the first does not
  move the second. A callable labels the chain by its name and hashed
  signature (``_jsts_callable_label``), so the locals of a getter
  and its setter or of two redeclared functions do not tie. Classes, interfaces, enums and type aliases mint
  ``overload_arity.scoped_table_stable_id``. A top-level declaration's scope
  is empty, and a member of a top-level class has its class as its scope.
  The emitted ``qualified_name`` carries the enclosing classes and
  TypeScript namespaces (``A.B.C.go``)
- The typed stable_id leaves a function or constructor type's parameter
  names out of every type it hashes (``_jsts_without_function_type_names``:
  ``(x: number) => void`` reads ``(number) => void``; a rest keeps ``...``,
  an optional ``?``, a ``this:`` parameter stays), so renaming a callback's
  inner parameter moves no id
- A parameter's default value is hashed as ``...``, at any depth of the
  parameter (``_jsts_hashed_text``): ``f(x: number = 5)`` and
  ``f(x: number = 6)`` are one function, and ``f(x: number)`` another
- A typed parameter's optional mark ``?`` and rest mark ``...`` are hashed
  before its type, in a function type's spelling (``x?: T`` -> ``?T``,
  ``...xs: T[]`` -> ``...T[]``; ``_ts_parameter_mark_edits``), so
  ``f(x?: number)`` and ``f(x: number)`` are two functions; the names-first
  normalizer alone would drop the marks with the name. An untyped parameter
  (``x?``, ``...xs``) is hashed whole, marks included
- A callable's own type-parameter clause is hashed in front of its
  signature, each type parameter written as its position with its bound
  (``_jsts_callable_hashed`` via ``normalize_with_type_parameters``):
  ``f<T extends string>(x: T): T`` hashes
  ``<$0 extends string>($0):$0``, so renaming ``T`` moves no id and two
  overloads that differ only in a bound do not tie. A type parameter's
  default (``<K = string>``) is hashed as ``...``, as a value parameter's
  is. A typed parameter's decorators are left out of the hash
  (``_ts_parameter_decorators``): ``@Up({ t: 'jpeg' }) file?: F`` hashes as
  ``file?: F``; left in, a decorator whose arguments hold a ``:`` would leak
  its tail and the parameter's name into the hash
- The typed stable_id reads its texts from the syntax tree
  (``_jsts_hashed_text``), where ``layout_free`` (language-blind) cannot tell
  layout from code: the ``&`` or ``|`` that opens an intersection or union
  written one member per line is left out (``x:\\n  & A\\n  & B`` hashes as
  ``A & B``, ``() =>\\n  | A\\n  | B`` as ``() => A | B``), and a
  hashed regex (a decorator argument on an untyped parameter) writes the
  whitespace of its pattern as escapes
  (``/a b/`` hashes as ``/a\\x20b/``, so ``/a  b/`` stays apart), and a
  comment is left out. The displayed signature keeps all three
- A static class member hashes ``static`` in the typed stable_id's
  ``decorators`` slot (``_jsts_member_decorators``; methods, accessors and
  fields, TypeScript and JavaScript), and a static method labels the scope
  chain with ``static`` before its callable label (``static run(x)``); an
  instance member hashes ``""``. So ``static error(m)`` and ``error(m)`` (and
  the callbacks inside them) do not tie and are not split by occurrence order
- ``field`` symbols for class properties and ``variable`` for module-level
  bindings
- One ``file`` symbol per module, anchoring top-level calls
- ``Symbol.is_exported``, decided both ways (INV-kubup,
  ``_mark_exported_symbols``) from the file's top-level ESM ``export``
  clauses and CommonJS ``module.exports = ...`` / ``exports.k = ...``
  assignments: a declaration they do not name is measured ``False``. Dotted
  member names (``Class.method``) stay ``False``, and the ``file`` symbol is
  left ``None``
- Import/require statements (edges)
- Function call relationships (edges)
- Method call relationships (edges)
- Object instantiation relationships (edges)
- Inheritance: ``extends`` / ``implements`` (edges); a base resolving to no
  project class/interface (after re-resolving an aliased import on its
  canonical name) gets an unresolved edge (confidence 0.5) with an
  ``ExternalRef`` ``dst_ref`` when an import names its module, else to the
  ``external`` placeholder with none; a base imported from a relative path
  emits nothing. A base imported from a package shown external (a Node core
  module, or a registry dependency a ``package.json`` declares and the repo
  does not define; ``_bare_specifier_is_external``) gets that unresolved
  edge even when a project class/interface shares its name
- Decorator application: ``decorated_by`` (edges); an unresolved or
  non-callable decorator gets an unresolved ``decorated_by`` edge to
  ``typescript:unresolved:0-0:<name>:unresolved``
- ``references`` edges for functions passed or stored rather than called:
  ``callback_argument_reference`` (a named function, or an inline anonymous
  callback, given as a call argument), ``object_field_reference``
  (``{onClick: handleClick}``, the shorthand ``{handleClick}``, and a
  function written inline under a key, ``{ create: function () {} }``, from
  the code that builds the object), and a chain
  between consecutive route-handler arguments
  (``app.post(p, auth, handler)``) tagged
  ``meta.framework_dispatch="middleware_chain"``. A function assigned to a
  property (``obj.h = fn``, ``module.exports = fn``, by name or written there) is an
  ``object_field_reference`` too, except where the write is a catalogued
  handler registration (``ws.onmessage = fn``, below), which is a
  ``callback_argument_reference`` like its ``addEventListener`` twin (WI-vubal).
  A function stored as a value (``f = handler``, ``const f = handler``, or an
  element of an array dispatch table ``[a, b]``) is a ``function_reference``;
  storing a function is not calling it, so taint does not walk that edge
- Handler registration by assignment (``ws.onmessage = h``): an unresolved
  ``calls`` edge with ``call_construct="assignment"``, emitted only when the
  receiver has a catalogue module and the property is one of its rows in
  ``JS_ASSIGNABLE_ROWS``
- ``module_attr_ref`` edges (``emit_module_attribute_refs``) for member reads
  on imported modules and on ``process`` / ``window`` / ``document`` /
  ``navigator``, anchored to the enclosing callable rather than the file. A
  read through an in-tree module object (``const b = require('@ws/b');
  new b.Engine()``) is rewritten to a ``references`` edge to the in-tree
  symbol with ``evidence_type="ast_name_read"``
  (``_retarget_in_tree_module_attrs``); any other read, such as an external
  module's, keeps its ``module_attr_ref``
- TypeScript type references — type alias / interface signatures —
  emitted as ``references`` edges carrying
  ``evidence_type="ast_type_ref"`` (refactoring blast radius); there is no
  separate ``type_ref`` edge type.

``Edge.dst_ref`` on UNRESOLVED call edges is populated only on some
paths. A call to a name imported from outside the repository sets it
explicitly to the canonical ``(lang, module_path, name)`` triple resolved
through the per-file ``named_import_originals`` map, so renamed imports
(``import { foo as bar }``) attribute to ``foo``, not ``bar`` (a name
imported from a repository file goes to the shared pass under ``bar``); a bare
known-global call (``fetch``) sets it too. Edges built by
``make_unresolved_edge`` get one derived from their module hint unless
that hint is the ``external`` placeholder, in which case ``dst_ref`` is
``None``. The namespace-alias, known-global-receiver and
``<mod>.promises`` method-call fallbacks encode the module only in the
``dst`` string and set no ``dst_ref``. A cross-file call that RESOLVES to
a symbol in the graph carries no ``dst_ref`` — ``dst`` already names the
target.

Call-Site Resolution
--------------------
ADR-0064 (shared call resolution): the analyzer binds a call only on evidence
JavaScript itself gives and that it has in hand, and hands every other call to
the shared pass (the ``inherited_calls`` linker) with facts. No route looks a
callee up by its name among the repository's declarations, by the npm package
it sits in, or by a file's table of short names: those are guesses.

- **The table** (``_import_scopes``): per file an ``ImportScope`` whose
  modules are FILES of the repository, the file the js-module linker's own
  ``SpecifierResolver`` says a specifier names (one resolver for both). A
  named or destructured import is ``add_named``; ``import * as m`` and
  ``const m = require(..)`` (the module object) are ``add_namespace``; a
  default import is ``add_named`` of the declaration the file's
  ``export default`` names, and ``const X = require(..)`` of a file whose
  ``module.exports`` is a class or function it declares is ``add_named`` of
  that declaration. What a file passes on (``export {a as b} from``,
  ``export * from``, a local binding exported under another name) goes in
  ITS table as a re-export, which the shared lookup follows. A binding to a
  library, a Node core module, a path that does not exist or a file no
  JS/TS parse produced is left out. Returned in
  ``AnalysisResult.import_scopes``.
- **Bare identifiers** (``helper()``): ``_ScopeBinder`` walks the scopes
  enclosing the identifier (parameters, ``catch`` and loop bindings, each
  block's declarations with ``var`` hoisted, then the file's module scope and
  imports) and binds a declaration found by POSITION (``lexical_scope``); a
  parameter or local value is a callee nothing can name and emits nothing,
  except a ``const`` whose initializer is a bare identifier the same walk
  binds, from the initializer's position, to a function of this file
  (``const h = target; h()``, at any scope, through a chain of such
  constants): the call binds that function, since a ``const`` is never
  rebound (``_ScopeBinder.const_function``). A module-level ``const`` holding
  anything else binds its variable node; a ``let`` / ``var`` alias is not
  followed. A name an import of a repository file binds goes out unresolved
  under its LOCAL name, which the table is keyed by (the shared pass binds
  it, ``import``). A name imported from elsewhere keeps the named-import
  unresolved edge (the original name, the module as hint, for the
  io-boundary catalogue); a called library module binding emits the
  module's ``default``; a name nothing binds emits the ``external``
  placeholder (WI-fahod). JavaScript has no implicit ``this``: a bare call
  inside a class is never a call of the class's method.
- **Member calls** (``obj.m()``): ``this.m()`` binds the enclosing class's
  member declared in this file (``own_type``); otherwise, and for
  ``super.m()`` (``super_receiver``), the stub carries the enclosing class's
  name and id for the shared pass's ancestor walk. A class EXPRESSION
  (``ns.K = class {...}``) owns its ``this`` too: its own member, found by
  position, is ``own_type``; there is no class symbol to start a walk at, so
  anything else is the placeholder. A receiver typed by a member of the
  enclosing class (``this.prop``: what ``_class_member_types`` says the
  class declares or assigns it), a ``new``, a parameter annotation, a
  declarator annotation (``const x: T``, which wins over its value) or a
  declared return type binds the type's member when this
  file declares the type (``receiver_type``), and otherwise carries
  ``receiver_type_hint`` (``ns.K`` for ``new ns.K()`` through a repository
  namespace binding). A namespace or default binding of a repository file
  (``util.f()``), a class this file declares or imports by name
  (``Util.f()``) and a namespace binding's class (``ns.Util.f()``) go out
  with ``qualifier``. A library namespace's member, a receiver
  typed by a named import of an external module (``receiver_type_hint`` and
  the module), a bare ``JS_KNOWN_GLOBALS`` receiver, a catalogued
  constructor's module (``var_ctor_modules``), a ``<mod>.promises`` chain and
  an inline ``new X().m()`` take their module's unresolved edge. Anything
  else takes the ``external`` placeholder with ``call_construct="method"``.
  A computed key spelled by a literal (``ws['send'](x)``) runs the same
  cascade; any other key (``obj[k](x)``) emits that placeholder named
  ``<computed>`` (WI-vipos).
- **``new``** (``instantiates``; the shared pass binds no ``instantiates``
  stub of a table whose modules are files, so the analyzer binds these): a
  class the call site sees in scope (``lexical_scope``), else the class the
  table's binding names in its file, a barrel file followed to the declaring
  one (``import``), else the run-wide class table by name. A construction no
  class of the run matches (a library's ``new Pool()``, a global
  ``new Map()``) is still emitted as an unresolved ``instantiates`` stub
  with ``call_construct="constructor"``, under the module its import names,
  written with the name the module exports (``import { Pool as P }``;
  ``new P()`` gives ``Pool``), or under the ``external`` placeholder when no
  import names one.
- **Enclosing function**: ``_get_enclosing_function`` finds the caller by
  ``symbol_by_position`` (path, line, column), so duplicate names across
  files do not collide. The function-declaration and method branches
  fall back to a name-keyed ``global_symbols`` lookup (same file only) when
  the position lookup misses.
- **Edge annotation**: ``stamp_io_mode_from_call`` records the literal mode
  argument (the flags of ``fs.open``) as ``io_mode`` on the edges a call
  produced, and ``annotate_dataflow`` (ADR-0015) annotates each file's edges
  from AST context. ``_stamp_listener_event_crossing`` writes
  ``io_target_kind`` on ``process.on`` / ``WebSocket.addEventListener`` /
  ``EventSource.addEventListener`` edges from the literal event argument:
  the crossing kind for an event that carries outside data, ``in_memory``
  for one that does not, ``unresolved`` for a non-literal event (rules in
  ``_LISTENER_EVENTS``). ``_stamp_callee_token`` writes ``callee_token``
  (the line and byte column of the callee's name token) on each ``calls``
  edge whose callee that token names: the key at which the site-resolution
  linker joins a semantic backend's index (scip-typescript) to the stub.
  A ``new`` expression that resolves to no class of the run is an
  unresolved ``instantiates`` edge that states the same two facts a call
  does: the constructed name's token (``_constructed_name_token``) and
  how many arguments it writes (``_construction_argument_count``, none for
  a spread). The construction of a global a catalogue row names
  (``JS_KNOWN_GLOBAL_CONSTRUCTIONS``: ``Date``, ``Function``, the ``Intl``
  services) carries that global as its module, unless the file binds the
  name itself. A construction written THROUGH a name the file does not bind
  (``new Intl.Collator()``, ``new window.WebSocket(u)``) is such an edge
  too: a member of the global object (``JS_GLOBAL_OBJECTS``) is the global
  of that name, and a member of any other global is that namespace's, named
  ``Intl.Collator`` when a row names it and left to a type backend
  otherwise. The constructed name is then looked up as nothing else (not a
  class of the repository, not an import of that name).

Rich Metadata (ADR-3aaa)
------------------------
Class and method symbols include rich metadata in their `meta` field:

**Class metadata:**
- `decorators`: List of decorator dicts with name, args, kwargs
  Example: `@Controller('/users')` → `{"name": "Controller", "args": ["/users"], "kwargs": {}}`
- `base_classes`: List of base class/interface names including generics
  Example: `extends Repository<User> implements IService` → `["Repository<User>", "IService"]`

**Interface metadata:**
- `base_classes`: the interface's `extends` bases (WI-kalug), every one an
  `extends` base. Example: `interface C extends A, ns.B<T>` → `["A", "ns.B<T>"]`

**Method metadata:**
- `decorators`: List of decorator dicts with name, args, kwargs
  (a NestJS route path is read off the decorators for ``stable_id``
  construction, but is NOT copied into method ``meta``)

**Other metadata:** class ``field`` symbols carry `decorators` too (lit
``@property``), module variables carry `constructed_from` (the callee of
their initializer: ``new Koa()`` gives ``"Koa"``, ``express.Router()`` gives
``"express.Router"``), and inline callbacks / IIFEs carry `anonymous: True`.

If tree-sitter is not installed, the analyzer gracefully degrades and
reports the pass as skipped with reason.

How It Works
------------
1. Check if tree-sitter and language grammars are available
2. If not available, return empty result with skip reason
3. Three-pass analysis:
   - Pass 1: Parse all JS/TS files plus the <script> blocks of Svelte / Vue
     files, and extract all symbols into the global registry; then build
     each file's import table (``_import_scopes``, ADR-0064)
   - Pass 2: Detect calls; bind those the file's own evidence settles and
     emit the rest with facts for the shared pass (see Call-Site
     Resolution). A
     call that hands a LOCAL function to a library call is also recorded
     as a registration UsageContext (WI-movur; ``_record_registrations``):
     kind ``call``; ``context_name`` the callee as written, a chained
     receiver collapsed through its calls (``program.command('x')
     .action(f)`` -> ``program.action``, ``io.of('/a').on`` -> ``io.on``,
     ``yargs(argv).command`` -> ``yargs.command``) and a bare callee written
     as its import (``koa-mount``, ``<module>.<export>``); ``position``
     ``args[i]``, or ``args[i].<key>`` / ``[j]`` for a function in an
     option object or array; ``symbol_ref`` the function (a named one
     resolved like any value reference, or an inline one the analyzer made
     a ``_cb_<method>`` symbol of); metadata ``receiver``, ``method``,
     ``first_string_arg`` and, where the file shows what
     the receiver was bound to, ``receiver_source`` / ``receiver_module``.
     It is recorded only when a shipped ``usage:`` row names the call at
     that argument's position (``framework_patterns.usage_row_names_call``;
     no call name is listed here), when the call's own edges do not name
     repository code (``_names_repository_code``: bound here to a symbol of
     the repository, or handed to the shared pass with a fact that points
     into it: ``enclosing_class``, ``qualifier``, a ``receiver_type_hint``
     whose head this file's table or classes bind, or a bare non-method call
     name its table binds), and never
     for the positional handler of an Express-style route call (the route
     extractor's). The shipped JavaScript rows (express, koa, fastify, hapi,
     restify, adonisjs, socketio, cli-js and electron among them) turn them
     into middleware, error handlers, websocket / event / IPC handlers and
     commands.
   - Pass 3: Build framework UsageContexts straight from each file's AST
     (Express/Hapi routes, Next.js file routes, index-file library
     exports, SPA/Electron bootstrap calls, HTTP-server handler calls, and
     the Electron preload script: a ``contextBridge`` exposure or a literal
     ``webPreferences.preload`` path)
4. Post-passes over all files' symbols: ``extends`` / ``implements`` from
   ``meta.base_classes``, ``decorated_by`` from ``meta.decorators``, and
   ``references`` edges with evidence_type ``ast_type_ref`` from TypeScript
   type-alias and interface declarations (read from the parse trees)
5. Parse ``package.json`` and lockfiles via
   ``npm_deps.parse_npm_dependencies`` and return them as the result's
   ``dependency_manifest`` (only when its scoped table is non-empty), which
   gives JS/TS boundary nodes their ``directness`` (WI-juzaj)

Svelte / Vue Support
--------------------
Svelte and Vue files contain <script> blocks with TypeScript or JavaScript.
We extract these blocks, preserving line numbers for accurate spans,
and analyze them using the appropriate tree-sitter grammar. One extractor
(``_extract_sfc_scripts``) serves both hosts. The grammar is read from the
tag's ``lang`` attribute wherever it sits among the attributes, in any HTML
quoting (WI-zakij): ``ts`` / ``typescript`` take the TypeScript grammar,
``tsx`` its TSX variant, anything else (or no ``lang``) the JavaScript
grammar. The tag scan is quote-aware, so Vue's ``generic="T extends A<B>"``
does not end the tag at its ``>``; a self-closing ``<script src=... />`` has
no body and is skipped.

A component yields ONE file symbol however many blocks it has (WI-rolub;
``_parse_sfc_blocks``): its language is the component's own (``vue``,
``svelte``; WI-vavag), and its span covers every block. Each block
is still parsed and walked on its own (its members keep their block's
language), but all blocks fold that one file symbol's identity anchor, and
pass 2 anchors every block's file-level edges (imports, requires) on it.

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Graceful degradation ensures CLI still works without tree-sitter
- Tree-sitter provides accurate parsing even for complex syntax
- Three-pass allows cross-file call resolution and usage-context capture
- Svelte / Vue support reuses existing TS/JS parsing infrastructure
- Uses iterative traversal (``iter_tree``) for the main walks, and the
  helpers that follow a nest keep their own stack
  (``_collect_type_identifiers``, ``_extract_route_objects``,
  ``_get_receiver_name``, ``_pattern_binding_names``,
  ``_registration_receiver``), so no nesting ends the pass in a
  RecursionError. Three recurse within a bound: ``_ts_value_to_python``
  (32 levels of arrays), ``_registration_handlers`` (two levels) and
  ``_extract_component_from_jsx`` (through a ``{...}`` holding another)
- Reads the nodes around a node from one walk down from the root
  (``_js_ancestors``, a ``TreeAncestors``), never by climbing: tree-sitter answers each
  ``parent`` by a walk down, so a climb from each call of a nest
  (callbacks in callbacks, a promise chain, a minified bundle) costs the
  cube of its depth. Every helper that walks up (``_get_enclosing_function``,
  the scope binder, the scope chains a stable id hashes, the enclosing
  class) takes those nodes as ``around``

IMPORTED TYPE NAMES (history: WI-palus). Every type a typed
stable id hashes is written through the file's named, namespace and default imports
(``_jsts_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import functools
import json
import posixpath
import re
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING, Any, Callable, ClassVar, Iterable, Iterator, Optional, Sequence, TypeAlias,
)

from hypergumbo_core.axis_meta_keys import write_meta_key
from hypergumbo_core.discovery import find_files
from hypergumbo_core.framework_patterns import usage_row_names_call
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, Symbol, UsageContext,
    callee_name_of, make_pass_id,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.supply_chain import own_package_name
from hypergumbo_core.taxonomy import get_language
from hypergumbo_core.js_package_entry import (
    is_node_core_module, nearest_package_root,
)
from hypergumbo_core.qualified_name_axis import (
    QUALIFIED_NAME_SEPARATORS,
    separator_for_language,
)
from hypergumbo_core import resolved_by
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.type_visibility import declaring_files, without_type_arguments
from hypergumbo_core.linkers.js_module import SpecifierResolver
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    AnalysisResult,
    TreeSitterAnalyzer,
    ancestor_labels,
    called_expression,
    emit_module_attribute_refs,
    stamp_io_mode_from_call,
    symbols_by_path_index,
    symbols_for_path,
    make_symbol_id,
    make_unresolved_edge,
    populate_docstrings_from_tree,
    find_child_by_field,
    iter_tree,
    TreeAncestors,
    make_file_id,
    record_partial_parse,
    skipping_failed_file,
    make_file_stable_id,
    make_route_stable_id,
    make_route_symbol,
    make_typed_stable_id,
    make_variable_stable_id,
    layout_free,
    node_text as _node_text,
    declares_async,
    distinguish_same_line_ids,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    normalize_generic_params,
    normalize_with_type_parameters,
    resolving_type_names,
)
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    MergeAnchor,
    last_segment,
    register_analyzer,
)
from hypergumbo_core.analyze.var_scope import ScopedVarTypes
from hypergumbo_core.dataflow import annotate_dataflow, get_dataflow_config
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
    extract_preceding_doc_comment,
)
from hypergumbo_core.overload_arity import scoped_table_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE
from hypergumbo_core.run_status import count_step, stage_begin, stage_end

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("javascript")

# ADR-0015: Dataflow config for JS/TS — loaded once at module level
_df_config = get_dataflow_config("javascript")


def find_js_ts_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all JS/TS files in the repository, excluding common non-source dirs.

    Includes the module-variant extensions ``.mjs``/``.cjs`` (ES-module /
    CommonJS JavaScript) and ``.mts``/``.cts`` (their TypeScript counterparts);
    without them whole CommonJS service files go undiscovered (WI-zavad)."""
    yield from find_files(
        repo_root,
        ["*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs", "*.mts", "*.cts"],
        max_files=max_files,
    )


def find_svelte_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all Svelte files in the repository."""
    yield from find_files(repo_root, ["*.svelte"], max_files=max_files)


def find_vue_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all Vue SFC files in the repository."""
    yield from find_files(repo_root, ["*.vue"], max_files=max_files)


# One ``<script ...>`` element of a Svelte / Vue single-file
# component (WI-zakij). Group 1 is the opening tag's attribute text, group 2 the body
# (None for a self-closing ``<script ... />``, which has no body to parse and
# must not pair with the NEXT block's ``</script>``). The attribute text is
# quote-aware, so a ``>`` inside a quoted value -- Vue 3.3's
# ``generic="T extends Record<string, unknown>"`` -- does not end the tag. The
# grammar is decided from the attributes afterwards (``_script_block_lang``),
# never by the position of ``lang`` in the tag, so ``<script context="module"
# lang="ts">``, ``<script type="module" lang="ts">`` and ``<script setup
# generic="T" lang="ts">`` all take the TypeScript grammar.
_SFC_SCRIPT_RE = re.compile(
    r"<script(?=[\s/>])((?:[^>\"'/]|/(?!>)|\"[^\"]*\"|'[^']*')*)"
    r"(?:/>|>(.*?)</script\s*>)",
    re.DOTALL | re.IGNORECASE,
)

# One attribute of an opening tag: its name, then an optional value in any of
# HTML's three spellings (double-quoted, single-quoted, unquoted). Scanning
# whole attributes, rather than searching for ``lang=``, keeps a ``lang=``
# inside another attribute's quoted value (``title="lang=ts"``) or a
# ``data-lang`` attribute from deciding the grammar.
_TAG_ATTR_RE = re.compile(
    r"""([^\s"'=<>/`]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?"""
)

# ``lang`` values read with the TypeScript grammar. ``tsx`` takes the TSX
# variant (TypeScript plus JSX), as a ``.tsx`` file does; any other value
# (absent, ``js``, ``jsx``, ...) takes the JavaScript grammar, which reads JSX.
_TS_SCRIPT_LANGS = frozenset({"ts", "typescript", "tsx"})


def _script_block_lang(attr_text: str) -> str:
    """The lowercased ``lang`` value of a ``<script>`` tag's attributes.

    ``""`` when the tag has no ``lang``. The first ``lang`` wins, as in an
    HTML parser's handling of a duplicated attribute.
    """
    for match in _TAG_ATTR_RE.finditer(attr_text):
        if match.group(1).lower() == "lang":
            value = next((g for g in match.group(2, 3, 4) if g is not None), "")
            return value.strip().lower()
    return ""


@dataclass
class SfcScriptBlock:
    """One ``<script>`` block extracted from a Svelte or Vue file."""

    content: str
    start_line: int  # 1-indexed line where script content starts
    is_typescript: bool
    is_tsx: bool = False  # lang="tsx": the TSX grammar, not plain TypeScript


# Both hosts share one block type; the per-host names are aliases kept for
# callers that import them.
SvelteScriptBlock = SfcScriptBlock
VueScriptBlock = SfcScriptBlock


def _extract_sfc_scripts(source: str) -> list[SfcScriptBlock]:
    """Extract the ``<script>`` blocks of a single-file component.

    Svelte and Vue spell a script block the same way (Vue's ``setup``,
    Svelte's ``context="module"`` and either host's ``generic`` / ``type``
    are just more attributes), so one extractor serves both. Each block
    carries the line its content starts on and the grammar its ``lang``
    attribute selects, wherever that attribute sits in the tag.
    """
    blocks: list[SfcScriptBlock] = []
    for match in _SFC_SCRIPT_RE.finditer(source):
        content = match.group(2)
        if content is None:
            continue  # self-closing <script src=... />: no body
        lang = _script_block_lang(match.group(1))
        # The content starts on the line of the opening tag's closing ``>``
        # (the tag may span lines).
        content_start_line = source.count("\n", 0, match.start(2)) + 1
        blocks.append(
            SfcScriptBlock(
                content=content,
                start_line=content_start_line,
                is_typescript=lang in _TS_SCRIPT_LANGS,
                is_tsx=lang == "tsx",
            )
        )
    return blocks


class JstsTreeSitterAnalyzer(TreeSitterAnalyzer):
    """TreeSitterAnalyzer wrapper for JavaScript/TypeScript/Svelte/Vue files.

    Overrides ``analyze()`` entirely because JS/TS analysis is extremely
    complex: it handles multiple file types (JS, TS, Svelte, Vue), uses
    three passes (symbols, edges, usage contexts), and resolves names
    with its own ``NameResolver`` instances. The base class provides grammar
    availability checking via ``_check_grammar_available()``.
    """

    lang = "javascript"
    file_patterns: ClassVar[list[str]] = [
        "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs", "*.mts", "*.cts",
        "*.svelte", "*.vue",
    ]
    #: ``_analyze_javascript_impl`` shares the files of its passes over
    #: JS/TS files among forked workers.
    own_loop_in_workers = True
    grammar_module = "tree_sitter_javascript"

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run the JS/TS analysis (``_analyze_javascript_impl``)."""
        return _analyze_javascript_impl(repo_root, max_files=max_files)


_jsts_analyzer = JstsTreeSitterAnalyzer()


def is_tree_sitter_available() -> bool:
    """Check if tree-sitter and required grammars are available."""
    return _jsts_analyzer._check_grammar_available()


# Backwards compatibility alias
JsAnalysisResult: TypeAlias = AnalysisResult


@dataclass
class _ParsedFile:
    """Holds parsed file data for two-pass analysis.

    Type inference sources for variable method call resolution (e.g., client.send()):
    1. Direct constructor calls: client = new Client() → var_types['client'] = 'Client'
    2. Return type annotations (TypeScript): client = getClient() where
       getClient(): Client → var_types['client'] = 'Client'
    3. Parameter type annotations: constructor(private db: Database) → var_types['db'] = 'Database'
    4. A CATALOGUED constructor's module (INV-misup): ws = new WebSocket(u) →
       var_ctor_modules['ws'] = 'WebSocket'; s = new net.Socket() →
       'net.Socket'. Read only when the in-repo lookup for the receiver
       misses, so a project class never lands a module here.

    SCOPE (INV-zabud). Each of these closes with the function that binds it
    (``ScopedVarTypes``): a type one function gives its ``db`` does not type
    another function's ``db``. A binding made outside every function is seen
    by all of them. A CONSTRUCTOR's typed parameters are also kept for the
    file as the types of ``this.<name>`` receivers (``property_types``).

    A receiver none of these type (``obj.write(x)``) still emits the
    ``external`` placeholder with ``call_construct: method`` (WI-nasuf) —
    disclosure and walk coverage, not recall.

    NO TREE AFTER PASS 1. A tree takes about twenty times its file's bytes,
    and the analyzer's passes run over every file before the whole-repository
    steps, so a tree kept here for them held every file's tree at once.
    ``tree`` is None once Pass 1 is done with the file; what the steps after
    it read is kept as records (``export_forms``, ``implements_by_class``,
    ``type_references``, ``component_module_objects``), and Passes 2 and 3
    each parse the file again (``parse``), one file's tree at a time.
    """

    path: Path
    tree: "tree_sitter.Tree | None"
    source: bytes
    lang: str
    line_offset: int = 0  # For Svelte script blocks
    # Maps local alias -> module name for 'import * as alias' and 'import alias'
    namespace_imports: dict[str, str] | None = None
    # Maps imported local-name (alias or original) -> module path for
    # 'import { Foo as Bar } from "module"' (Bar -> module)
    named_imports: dict[str, str] | None = None
    # WI-kujom: maps local-alias -> original imported name for
    # 'import { Foo as Bar } from "module"' (Bar -> Foo). Powers
    # dst_ref / dst-string population: at the call site, the analyzer
    # sees ``Bar(...)`` but the canonical name for downstream
    # consumers is ``Foo``. Same key set as named_imports.
    named_import_originals: dict[str, str] | None = None
    # WI-halol: the name this file's ``export default`` declaration binds
    # (``export default function cDefault``, ``export default class X``,
    # ``export default x``), or None. In memory only; read by
    # ``_file_defaults`` for the table's default-import bindings.
    default_export: str | None = None
    # WI-halol: the namespace_imports aliases that ARE the module object
    # (``import * as m``, ``const m = require(...)``); see
    # ``_extract_namespace_imports``.
    module_objects: frozenset[str] = frozenset()
    # ``_require_bindings`` of the tree, read in pass 1 for ``_import_scopes``.
    require_bindings: dict[str, str] | None = None
    # Pass 1's records for the steps after Pass 3 (see NO TREE AFTER PASS 1):
    # what the file passes on to its importers (``_import_scopes``); its
    # classes' ``implements`` names, last segment, no type arguments
    # (``_extract_inheritance_edges``); each top-level type alias or interface
    # with the type names its body references (``_extract_type_reference_edges``).
    export_forms: "_ExportForms" = field(default_factory=lambda: _ExportForms([], [], []))
    implements_by_class: dict[str, set[str]] = field(default_factory=dict)
    type_references: list[tuple[str, list[str]]] = field(default_factory=list)
    # A component block's module objects, read for the component's import
    # scope only: Pass 2 reads the block without them (``module_objects``).
    component_module_objects: frozenset[str] = frozenset()
    # A component block's grammar, ``(is_typescript, tsx)``; None: the one
    # the file's suffix names.
    grammar: tuple[bool, bool] | None = None

    def parse(self) -> "tree_sitter.Tree":
        """The file's (or block's) tree, parsed again with Pass 1's grammar."""
        parser = (
            _get_parser_for_lang(*self.grammar) if self.grammar is not None
            else _get_parser_for_file(self.path)
        )
        assert parser is not None  # Pass 1 parsed it with this grammar
        return parser.parse(self.source)


def _tree_records(tree: "tree_sitter.Tree", source: bytes) -> dict[str, Any]:
    """What a ``_ParsedFile`` keeps of its tree for the whole-repository steps."""
    return {
        "export_forms": _export_forms(tree, source),
        "implements_by_class": _implements_by_class(tree, source),
        "type_references": _type_references(tree, source),
    }


# Node-type groups the filtered passes read (``_nodes_of``).
_IMPORT_STATEMENTS = frozenset({"import_statement"})
_VARIABLE_DECLARATORS = frozenset({"variable_declarator"})
_VARIABLE_DECLARATIONS = frozenset({"variable_declarator", "lexical_declaration"})
_CALL_EXPRESSIONS = frozenset({"call_expression"})
#: What stands in callee position where a call has type arguments and an
#: operator before it: ``await f<T>(x)``, ``!f<T>(x)``, ``a + f<T>(x)``.
_MISPLACED_OPERATORS = ("await_expression", "unary_expression", "binary_expression")
_EXPORT_STATEMENTS = frozenset({"export_statement"})
_PRELOAD_NODES = frozenset({"call_expression", "pair"})


class _NodeIndex:
    """One file's nodes of the given type groups, from ONE walk of its tree.

    WHY. A file's passes each walked the whole tree in Python to pick out one
    node type: pass 1 walked it eleven times (imports, ``require``
    declarations, destructured ``require``, type declarations, React.lazy
    declarations, twice over through ``_jsts_type_names``), the usage-context
    pass four to six more. On devtools/client those walks were most of the
    JavaScript stage. The driver builds one index per file per pass and hands
    it to every pass of that file; it is dropped with the loop iteration, so
    at most one file's index is alive.

    ORDER IS ``iter_tree``'s. Each group's list is filled during one
    ``iter_tree`` walk, so it holds exactly the nodes a filtered ``iter_tree``
    loop met, in the same order: a pass that keeps the last binding of a name
    (``bound[name] = ...``) keeps the same one. A tree-sitter query was not
    used: its captures do not come in that order.
    """

    __slots__ = ("_found",)

    def __init__(
        self, root: "tree_sitter.Node", groups: "tuple[frozenset[str], ...]",
    ) -> None:
        found: dict[frozenset[str], list["tree_sitter.Node"]] = {
            group: [] for group in groups
        }
        lists_by_type: dict[str, list[list["tree_sitter.Node"]]] = {}
        for group, nodes in found.items():
            for node_type in group:
                lists_by_type.setdefault(node_type, []).append(nodes)
        for node in iter_tree(root):
            for nodes in lists_by_type.get(node.type, ()):
                nodes.append(node)
        self._found = found

    def get(self, group: frozenset[str]) -> "list[tree_sitter.Node] | None":
        """The group's nodes in walk order, or None when it was not indexed."""
        return self._found.get(group)


def _nodes_of(
    root: "tree_sitter.Node", group: frozenset[str], index: "_NodeIndex | None",
) -> "Iterable[tree_sitter.Node]":
    """The nodes under ``root`` whose type is in ``group``, in ``iter_tree``
    order: from ``index`` when it holds the group, else by a walk."""
    found = index.get(group) if index is not None else None
    if found is not None:
        return found
    return (node for node in iter_tree(root) if node.type in group)


# The groups the usage-context pass reads; pass 1's are listed where its
# index is built, since one of them is defined further down.
_USAGE_CONTEXT_GROUPS = (_CALL_EXPRESSIONS, _EXPORT_STATEMENTS, _PRELOAD_NODES)


def _make_symbol_id(
    path: str, start_line: int, end_line: int, name: str, kind: str, lang: str,
    *, column: Optional[int] = None,
) -> NodeId:
    """Generate a location-based ID via the shared ADR-0036 minter.

    Delegates rather than re-implementing the grammar as an f-string: a private
    copy silently opts out of the minter's name-slot sanitization (WI-sikar).
    The argument order differs from ``make_symbol_id`` (``lang`` last) because
    every call site in this module passes it that way. ``column`` is the
    minter's: the ``@<column>`` of an anonymous callback's id.
    """
    return make_symbol_id(lang, path, start_line, end_line, name, kind, column=column)


def _get_language_for_file(file_path: Path) -> str:
    """Determine language based on file extension.

    ``.mts``/``.cts`` are TypeScript (ES-module / CommonJS variants);
    ``.mjs``/``.cjs`` fall through to JavaScript like ``.js``."""
    suffix = file_path.suffix.lower()
    if suffix in (".ts", ".tsx", ".mts", ".cts"):
        return "typescript"
    return "javascript"


def _get_parser_for_file(file_path: Path) -> Optional["tree_sitter.Parser"]:
    """Get appropriate tree-sitter parser for file type."""
    try:
        import tree_sitter
        import tree_sitter_javascript
    except ImportError:
        return None

    suffix = file_path.suffix.lower()
    parser = tree_sitter.Parser()

    if suffix in (".ts", ".tsx", ".mts", ".cts"):
        try:
            import tree_sitter_typescript

            if suffix == ".tsx":
                lang_ptr = tree_sitter_typescript.language_tsx()
            else:
                lang_ptr = tree_sitter_typescript.language_typescript()
            parser.language = tree_sitter.Language(lang_ptr)
            return parser
        except ImportError:
            # Fall back to JavaScript parser for TS files
            parser.language = tree_sitter.Language(tree_sitter_javascript.language())
            return parser
    else:
        parser.language = tree_sitter.Language(tree_sitter_javascript.language())
        return parser


#: Node modules that publish a ``promises`` sub-namespace, which is ALSO
#: importable as ``<mod>/promises``. Node's own documented set.
#:
#: WHY AN ALLOWLIST RATHER THAN "any ``<ident>.<prop>``". A general rule would
#: emit ``axios/defaults`` for ``axios.defaults.get()`` -- a module that does not
#: exist, which is exactly what INV-fazim refuses: a slot must name a path that
#: is real, not one assembled from whatever property happened to be written.
#: Every name here has a real ``<mod>/promises`` twin, so the slot is TRUE
#: whether or not the catalogue currently carries rows for it, and rows added
#: later work with no further change.
_JS_PROMISES_SUBMODULE_PARENTS = frozenset({
    "fs", "dns", "stream", "readline", "timers",
})


def _promises_submodule(
    obj_node: "tree_sitter.Node",
    source: bytes,
    namespace_imports: "dict[str, str] | None",
) -> "str | None":
    """``<mod>/promises`` for a receiver spelled ``<mod>.promises``, else ``None``.

    Node's promise API has two spellings: ``require('fs/promises').readFile``
    and ``fs.promises.readFile`` (the documented pre-ESM form, still common).
    The direct one reaches the catalogue through its import binding; the
    dotted one needs this, because ``obj_name`` upstream is set only for a
    bare ``identifier`` and ``fs.promises`` is a ``member_expression``
    (WI-vihop).

    THREE BINDINGS, ONE ANSWER, because ``_extract_namespace_imports`` already
    binds all three the same way: ``const fs = require('fs')``, ``import fs from
    'fs'`` and ``import * as fs from 'node:fs'``. The inline
    ``require('fs').promises`` is read straight off the call.

    THE SLOT SPELLING IS THE ONE THE DIRECT REQUIRE ALREADY EMITS
    (``fs/promises``), reused rather than re-invented; production classifies
    both it and the dotted form to the same rows, and two spellings of one fact
    drift the first time either is edited.
    """
    prop = None
    base = None
    for child in obj_node.children:
        if child.type == "property_identifier":
            prop = _node_text(child, source)
        elif child.is_named and child.type not in ("optional_chain", "comment"):
            base = child
    if prop != "promises" or base is None:
        return None
    module = None
    if base.type == "identifier" and namespace_imports:
        module = namespace_imports.get(_node_text(base, source))
    elif base.type == "call_expression":
        module = _require_module_string(base, source)
    if module is None:
        return None
    module = _normalize_import_module_hint(module)
    if module not in _JS_PROMISES_SUBMODULE_PARENTS:
        return None
    return f"{module}/promises"


#: Confidence of a call to a member of a NAMED library module (an imported
#: package, a known global, Node's ``promises`` sub-namespace). The call
#: leaves the repository, so it is unresolved; its owner is written at the
#: call site, which a bare unresolved call (0.40) cannot say, and the I/O
#: catalogue reads these edges at the default 0.5 cut-off.
_LIBRARY_MEMBER_CALL_CONFIDENCE = 0.70


def _library_member_call(
    lang: str, caller_id: str, module: str, member: str, line: int, run_id: str,
) -> Edge:
    """The unresolved ``calls`` edge for ``module.member(..)`` where ``module``
    is a library the call site names (``_LIBRARY_MEMBER_CALL_CONFIDENCE``)."""
    return Edge.create(
        src=caller_id,
        dst=f"{lang}:{module}:0-0:{member}:unresolved",
        edge_type="calls",
        line=line,
        origin=PASS_ID,
        origin_run_id=run_id,
        evidence_type="ast_call",
        # ADR-0039 caller-valued: the call site names the library that owns
        # the member, which the pathway's unresolved base does not know.
        confidence=_LIBRARY_MEMBER_CALL_CONFIDENCE,
        is_resolved=False,
    )


def _normalize_import_module_hint(module: str) -> str:
    """Normalise an import path to a module hint usable in symbol IDs.

    Symbol IDs are colon-delimited (``lang:module:span:name:kind``) so a
    raw ``node:fs`` import path would corrupt the parse downstream.  We
    strip the ``node:`` prefix (Node 16+ canonical form for built-ins)
    and the relative-path leaders (``./``, ``../``) so the module hint
    becomes the bare module name expected by the I/O catalog
    (``fs``, ``child_process``, ``axios``).

    URL imports (``https://cdn/x``) and Deno specifiers (``npm:lit``,
    ``jsr:@std/foo``) carry their own ``:`` which would inject extra segments
    into the colon-delimited symbol ID, so their scheme is stripped and any
    residual ``:`` (e.g. a URL port) is sanitised to ``_``.

    Examples:
        node:fs           -> fs
        node:child_process -> child_process
        npm:lit@3         -> lit@3
        jsr:@std/foo      -> @std/foo
        https://cdn/x     -> cdn/x
        ./utils           -> utils
        ../helpers/git    -> helpers/git
        ../../            -> ..
        ./                -> .
        @scope/pkg        -> @scope/pkg (unchanged)
        npm: / ''         -> external

    The hint is an id's PATH slot, which is never empty (WI-zolat). A
    trailing ``/`` is dropped first: ``require('../../')`` names the same
    directory module as ``require('../..')``, which keeps its last ``..``,
    so the repository root required from ``examples/x/index.js`` (express)
    is ``..``, not ``''``. A specifier that names no module at all (an empty
    string, a bare scheme) is the ``external`` sentinel.
    """
    module = _strip_import_scheme(module)
    module = module.rstrip("/") or module
    while module.startswith("./") or module.startswith("../"):
        module = module[2:] if module.startswith("./") else module[3:]
    return module or "external"


def _strip_import_scheme(module: str) -> str:
    """Drop an import specifier's URL-style SCHEME, and only that (WI-fiham).

    THE ONE HOME for the scheme half of :func:`_normalize_import_module_hint`,
    which the CALL path uses. The IMPORT edge and the ``module_attr_ref`` edges
    read off the same binding go through it too, so one
    ``require('node:path')`` is spelled ``path`` on its calls, its import and
    its attribute reads alike. The coverage gate asks
    ``module_io_is_enumerated`` EXACTLY, so a raw ``node:path`` on the import
    would read as a module it cannot classify while the ``path`` grant covers
    the calls.

    ``node:`` names a Node built-in and nothing else, and ``require`` returns a
    core module ahead of any same-named ``node_modules`` package, so the bare
    spelling is the same module. The other prefixes go for the reason the call
    path drops them: their ``:`` would split the five-slot symbol id.

    The RELATIVE leaders (``./``, ``../``) are NOT stripped here. The call path
    strips them; these edges keep them, because
    ``io_boundary.is_definitionally_first_party`` reads them as the evidence
    that a module is the repository's own (INV-juvul).
    """
    for prefix in ("https://", "http://", "node:", "npm:", "jsr:"):
        if module.startswith(prefix):
            module = module[len(prefix):]
            break
    # Any residual ``:`` (URL port, deep deno specifier) would break the
    # colon-delimited symbol-id grammar (lang:module:span:name:kind).
    return module.replace(":", "_")


def _require_module_string(
    call_node: "tree_sitter.Node", source: bytes
) -> str | None:
    """Module string of a ``require('<literal>')`` call expression, else None.

    Mirrors the require-detection in :func:`_extract_edges`: the callee must be
    the bare identifier ``require`` and the first argument a string literal.
    Returns None for non-require calls (e.g. ``compute(x)``, ``obj.load(x)``)
    and for dynamic ``require(name)`` (no string literal), so a non-module
    binding never masquerades as a CommonJS import alias.
    """
    func_node = None
    args_node = None
    for child in call_node.children:
        if child.type in ("identifier", "member_expression"):
            func_node = child
        elif child.type == "arguments":
            args_node = child
    if func_node is None or func_node.type != "identifier":
        return None
    if _node_text(func_node, source) != "require" or args_node is None:
        return None
    for arg in args_node.children:
        if arg.type == "string":
            return _node_text(arg, source).strip("'\"")
    return None


def _extract_namespace_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
    module_objects: "set[str] | None" = None,
    nodes: "_NodeIndex | None" = None,
) -> dict[str, str]:
    """Extract namespace imports from a parsed tree.

    Tracks:
    - import * as alias from 'module' -> alias: module
    - import alias from 'module' (default import) -> alias: module
    - CommonJS ``const alias = require('module')`` -> alias: module (WI-zavad)

    Returns dict mapping alias -> module name. When ``module_objects`` is
    given, the aliases that ARE the module object -- ``import * as`` and a
    plain ``require`` -- are added to it (WI-halol). A default import's
    alias is the default export's VALUE, so ``x.m`` on it is a property of
    that value, not a member of the module, and it is not added.
    """
    namespace_imports: dict[str, str] = {}

    for node in _nodes_of(tree.root_node, _IMPORT_STATEMENTS, nodes):
        module_name = None
        alias = None

        for child in node.children:
            if child.type == "string":
                module_name = _node_text(child, source).strip("'\"")
            elif child.type == "import_clause":
                # Look for namespace_import or default import identifier
                for clause_child in child.children:
                    if clause_child.type == "namespace_import":
                        # import * as alias from 'module'
                        for ns_child in clause_child.children:
                            if ns_child.type == "identifier":
                                alias = _node_text(ns_child, source)
                                if module_objects is not None:
                                    module_objects.add(alias)
                    elif clause_child.type == "identifier":
                        # import alias from 'module' (default import)
                        alias = _node_text(clause_child, source)

        if module_name and alias:
            namespace_imports[alias] = module_name

    # CommonJS default-style binding: ``const fs = require('fs')`` /
    # ``var http = require('http')`` binds a module to a name exactly like an
    # ESM default/namespace import (WI-zavad). Registering it here lets member
    # calls (``fs.readFileSync()``) route through the same namespace resolution
    # (Case 2 / WI-vurop) in _extract_edges; without it CommonJS Node I/O is
    # invisible to the io-boundaries layer.
    for alias, module in _require_bindings(tree, source, nodes).items():
        namespace_imports[alias] = module
        if module_objects is not None:
            module_objects.add(alias)

    return namespace_imports


def _require_bindings(
    tree: "tree_sitter.Tree", source: bytes, nodes: "_NodeIndex | None" = None,
) -> dict[str, str]:
    """``alias -> module`` of each ``const alias = require('module')``.

    Destructuring (``const { x } = require(...)``) is a *named* import,
    handled by ``_extract_named_imports``; only a plain identifier name binds
    what ``require`` returns.
    """
    bound: dict[str, str] = {}
    for node in _nodes_of(tree.root_node, _VARIABLE_DECLARATORS, nodes):
        name_node = None
        value_node = None
        for child in node.children:
            if child.type in ("identifier", "object_pattern") and name_node is None:
                name_node = child
            elif child.type == "call_expression":
                value_node = child
        if value_node is None:
            continue
        module = _require_module_string(value_node, source)
        if module is not None and name_node is not None and name_node.type == "identifier":
            bound[_node_text(name_node, source)] = module
    return bound


def _extract_named_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
    nodes: "_NodeIndex | None" = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Extract named imports from a parsed tree.

    Tracks: ``import { Foo, Bar as Baz } from 'module'`` →
    named_imports = {Foo: module, Baz: module},
    originals = {Foo: Foo, Baz: Bar}.

    Returns a pair of dicts:
    1. ``named_imports``: local-name → module path. Used to
       disambiguate type references when multiple files define the
       same class name (e.g., monorepos with duplicate CatsService).
    2. ``named_import_originals``: local-name → original imported
       name (the name in the exporting module). For unaliased
       imports the value equals the key. WI-kujom: preserves the
       underlying name so call-emit can attribute the call to the
       canonical name, not the local alias.
    """
    named_imports: dict[str, str] = {}
    named_import_originals: dict[str, str] = {}

    for node in _nodes_of(tree.root_node, _IMPORT_STATEMENTS, nodes):
        module_name = None
        # Pairs of (local_name, original_name)
        import_pairs: list[tuple[str, str]] = []

        for child in node.children:
            if child.type == "string":
                module_name = _node_text(child, source).strip("'\"")
            elif child.type == "import_clause":
                for clause_child in child.children:
                    if clause_child.type == "named_imports":
                        for spec in clause_child.children:
                            if spec.type == "import_specifier":
                                # import { Foo as Bar } — use alias (Bar)
                                # import { Foo } — use original name (Foo)
                                alias_node = None
                                original_node = None
                                for sc in spec.children:
                                    if sc.type == "identifier":
                                        if original_node is None:
                                            original_node = sc
                                        else:
                                            alias_node = sc
                                if alias_node and original_node:
                                    import_pairs.append((
                                        _node_text(alias_node, source),
                                        _node_text(original_node, source),
                                    ))
                                elif original_node:
                                    orig = _node_text(original_node, source)
                                    import_pairs.append((orig, orig))

        if module_name:
            for local_name, original_name in import_pairs:
                named_imports[local_name] = module_name
                named_import_originals[local_name] = original_name

    # CommonJS destructuring: ``const { exec, spawn: sp } = require('cp')``
    # binds named exports exactly like ``import { exec, spawn as sp } from 'cp'``
    # (WI-zavad). Registering these lets a bare call (``exec()``) route through
    # the WI-banaf unresolved-named-import path in _extract_edges. The aliased
    # form preserves the canonical export name (``spawn``) over the local alias
    # (``sp``) — io-boundary catalogs key on the canonical name (cf. WI-kujom).
    for node in _nodes_of(tree.root_node, _VARIABLE_DECLARATORS, nodes):
        pattern_node = None
        value_node = None
        for child in node.children:
            if child.type == "object_pattern" and pattern_node is None:
                pattern_node = child
            elif child.type == "call_expression":
                value_node = child
        if pattern_node is None or value_node is None:
            continue
        module = _require_module_string(value_node, source)
        if module is None:
            continue
        for spec in pattern_node.children:
            if spec.type == "shorthand_property_identifier_pattern":
                local = _node_text(spec, source)
                named_imports[local] = module
                named_import_originals[local] = local
            elif spec.type == "pair_pattern":
                # ``{ readFile: rf }`` -> property_identifier (original) then
                # identifier (local alias).
                key_name = None
                local_name = None
                for sc in spec.children:
                    if sc.type == "property_identifier":
                        key_name = _node_text(sc, source)
                    elif sc.type == "identifier":
                        local_name = _node_text(sc, source)
                if key_name is not None and local_name is not None:
                    named_imports[local_name] = module
                    named_import_originals[local_name] = key_name

    return named_imports, named_import_originals


def _disambiguate_by_import(
    import_path: str,
    file_path: Path,
    full_name: str,
    symbols_by_name: dict[str, list["Symbol"]],
) -> "Symbol | None":
    """Disambiguate same-named symbols using the import path.

    When multiple files define the same symbol name (e.g., NestJS monorepo with
    duplicate CatsService in different apps), uses the relative import path from
    ``import { Foo } from './module'`` to select the correct symbol.

    Resolves the import path relative to the importing file's directory and
    matches against candidate symbol file paths (with extension stripped).

    A bare specifier that names a package the tree defines (an npm workspace
    sibling, ``require('@ws/b')``) is answered by
    :func:`_in_tree_package_candidate` instead, even for a single candidate:
    that bind is the one the cross-package guard downstream would otherwise
    refuse (WI-rilof).

    Returns the matching Symbol, or None if disambiguation fails.
    """
    candidates = symbols_by_name.get(full_name)
    if not candidates:
        return None
    if not import_path.startswith("."):
        return _in_tree_package_candidate(import_path, file_path, candidates)
    if len(candidates) < 2:
        return None  # No disambiguation needed

    # Resolve import path relative to importing file's directory
    # e.g., './cats.service' relative to '/repo/dir_b/controller.ts'
    # -> '/repo/dir_b/cats.service'
    resolved = (file_path.parent / import_path).resolve()
    resolved_str = str(resolved)

    for candidate in candidates:
        # Strip file extension: '/repo/dir_b/cats.service.ts' -> '/repo/dir_b/cats.service'
        candidate_stem = str(Path(candidate.path).with_suffix(""))
        if candidate_stem == resolved_str:
            return candidate

    return None


def _in_tree_package_candidate(
    specifier: str, file_path: Path, candidates: list["Symbol"],
) -> "Symbol | None":
    """The candidate a bare ``specifier`` imports from a package in the tree.

    ``require('@ws/b')`` in an npm workspace names a package whose source is
    analysed: its ``package.json`` declares ``"name": "@ws/b"``. The candidate
    is the one whose nearest ``package.json`` is that package's, and, for a
    subpath (``@ws/b/util``), whose file is the one the subpath names. Without
    this, the name lookup finds b's function and ``_is_cross_package`` refuses
    it, so the call lands on a ``javascript:@ws/b:0-0:helper`` stub and b's
    real function reads as uncalled (WI-rilof).

    A specifier no in-tree ``package.json`` names, more than one match, or a
    package importing itself by name returns None, leaving the call to the
    existing routes.
    """
    package = _js_package_name(specifier)
    own_root = nearest_package_root(file_path)
    matches = []
    for candidate in candidates:
        root = nearest_package_root(Path(candidate.path))
        if root is not None and root != own_root and _package_json_name(root) == package:
            matches.append((root, candidate))
    subpath = specifier[len(package):].lstrip("/")
    if subpath:
        # The subpath's file, or its directory's index, at the package root or
        # under ``src/`` -- the same places the js_module linker probes.
        matches = [
            (root, c) for root, c in matches
            if Path(c.path).with_suffix("") in {
                (root / subpath).with_suffix(""),
                (root / "src" / subpath).with_suffix(""),
            }
            or Path(c.path).parent in {root / subpath, root / "src" / subpath}
        ]
    return matches[0][1] if len(matches) == 1 else None


def _default_export_name(tree: "tree_sitter.Tree", source: bytes) -> str | None:
    """The name a file's top-level ``export default`` binds, or None.

    A declaration (``export default function f`` / ``class C``) binds its own
    name; ``export default f;`` re-exports a binding by name; an anonymous
    function (``export default () => 1``) is the symbol named ``default``
    (:data:`JS_DEFAULT_EXPORT_NAME`, WI-tobuf part 2). Any other anonymous
    default (``export default 42``, ``export default class {}``) binds
    nothing nameable here.
    """
    for node in tree.root_node.named_children:
        if node.type != "export_statement":
            continue
        if not any(child.type == "default" for child in node.children):
            continue
        if _jsts_default_export_function(node) is not None:
            return JS_DEFAULT_EXPORT_NAME
        for child in node.named_children:
            if child.type in (
                "function_declaration", "generator_function_declaration",
                "class_declaration", "abstract_class_declaration",
            ):
                return _find_name_in_children(child, source)
            if child.type == "identifier":
                return _node_text(child, source)
    return None


_MODULE_MEMBER_KINDS = frozenset({"function", "class", "variable"})


def _in_tree_module_member(
    module: str, file_path: Path, attr: str, symbols_by_name: dict[str, list["Symbol"]],
) -> "Symbol | None":
    """The in-tree symbol ``module.attr`` reads, or None (WI-halol).

    ``module`` is the specifier an import binding names. A bare one names an
    in-tree package only through ``_in_tree_package_candidate`` (exact package,
    and subpath file when given); a relative one names the file it resolves
    to, or that directory's ``index``. Exact matches only, never a suffix: a
    coincidentally named in-tree file is not an external module's member
    (INV-fahub, the reason python's WI-huhum retarget is exact too).
    """
    candidates = [
        s for s in symbols_by_name.get(attr, []) if s.kind in _MODULE_MEMBER_KINDS
    ]
    if not candidates:
        return None
    if not module.startswith("."):
        return _in_tree_package_candidate(module, file_path, candidates)
    resolved = (file_path.parent / module).resolve()
    matches = [
        c for c in candidates
        if Path(c.path).with_suffix("") == resolved
        or (Path(c.path).parent == resolved and Path(c.path).stem == "index")
    ]
    return matches[0] if len(matches) == 1 else None


def _module_object_reads(
    pf: "_ParsedFile", tree: "tree_sitter.Tree",
) -> frozenset[tuple[int, str, str]]:
    """``(line, module, attribute)`` of each member read made THROUGH a module object.

    The attribute emitter keys its edges by module, not by the alias the read
    went through, and one file may bind a module both ways
    (``const { helper } = require('@ws/b'); const b = require('@ws/b')``).
    ``b.Engine`` is the module's ``Engine``; ``W.Builder`` after ``import { W }
    from './w'`` is a property of the exported OBJECT ``W``. So the alias is
    read here, per read: a key some other binding also produces is ambiguous
    and left out.
    """
    namespace = pf.namespace_imports or {}
    named = pf.named_imports or {}
    through_object: set[tuple[int, str, str]] = set()
    through_other: set[tuple[int, str, str]] = set()
    for node in iter_tree(tree.root_node):
        if node.type != "member_expression":
            continue
        obj = node.child_by_field_name("object")
        prop = node.child_by_field_name("property")
        if obj is None or prop is None or obj.type != "identifier":
            continue
        alias = _node_text(obj, pf.source)
        module = namespace.get(alias) or named.get(alias)
        if module is None:
            continue
        key = (node.start_point[0] + 1, _strip_import_scheme(module), _node_text(prop, pf.source))
        (through_object if alias in pf.module_objects else through_other).add(key)
    return frozenset(through_object - through_other)


def _retarget_in_tree_module_attrs(
    edges: list[Edge], start: int, file_path: Path,
    symbols_by_name: dict[str, list["Symbol"]], run_id: str,
    module_object_reads: frozenset[tuple[int, str, str]],
) -> None:
    """Turn ``module_attr_ref`` reads of an in-tree module into ``references``.

    The shared emitter (``emit_module_attribute_refs``) knows imports, not the
    tree, so ``new b.Engine()`` after ``const b = require('@ws/b')`` comes out
    of it as a ``module_attr_ref`` to ``javascript:@ws/b:0-0:@ws/b.Engine`` --
    an external stand-in named by an in-tree package (INV-nuzas) beside the
    real instantiation. A read of an in-tree module OBJECT's member (a read made
    through a module-object alias, ``_module_object_reads``) is a
    ``references`` edge to it
    (evidence ``ast_name_read``, as python's WI-huhum retarget emits); that is
    not a taint call edge, so no taint frontier moves. Edges from ``start`` on
    are the ones this file's emitter call appended; an external module's read
    (``net.Socket``, ``process.env``) is left for the io-boundary rows.
    """
    for i in range(start, len(edges)):
        edge = edges[i]
        if edge.edge_type != "module_attr_ref":  # pragma: no cover - the emitter appends only these
            continue
        _lang, _, rest = edge.dst.partition(":")
        module, _, tail = rest.partition(":0-0:")
        qname = tail.rsplit(":", 1)[0]
        attr = qname[len(module) + 1:]
        if (edge.line, module, attr) not in module_object_reads:
            continue
        target = _in_tree_module_member(module, file_path, attr, symbols_by_name)
        if target is None:
            continue
        edges[i] = Edge.create(
            src=edge.src,
            dst=target.id,
            edge_type="references",
            line=edge.line,
            evidence_type="ast_name_read",
            origin=PASS_ID,
            origin_run_id=run_id,
        )


def _declared_callables(symbols: "list[Symbol]", repo_root: Path) -> dict[str, set[str]]:
    """Per file (repo-relative path), the names of its class and function
    symbols: what ``module.exports = X`` may name (``_file_defaults``)."""
    declared: dict[str, set[str]] = {}
    for sym in symbols:
        if sym.kind in ("class", "function"):
            path = Path(sym.path)
            rel = str(path.relative_to(repo_root)) if path.is_absolute() else sym.path
            declared.setdefault(rel, set()).add(sym.name)
    return declared


@dataclass
class _ExportForms:
    """What a file's top-level statements pass on to its importers, beyond
    the declarations it exports by their own names (``_export_forms``).

    ``passed_on``: ``(specifier, name, exported_as)`` per ``export {name as
    exported_as} from 'specifier'`` (``name`` may be ``default``).
    ``passed_on_all``: the specifiers of ``export * from``. ``renamed``:
    ``(local, exported_as)`` per export of a local binding under another name
    (``export {x as y}``, ``exports.y = x``, ``module.exports = {y: x}``).
    ``commonjs_whole``: the identifier ``module.exports = X`` assigns, or the
    name of the function written there (:func:`_assigned_function_name`).
    ``commonjs_members``: it also assigns ``exports.key`` / ``module.exports.key``.
    ``namespace_from``: how many ``export * as ns from`` the file holds.
    """

    passed_on: list[tuple[str, str, str]]
    passed_on_all: list[str]
    renamed: list[tuple[str, str]]
    commonjs_whole: str | None = None
    commonjs_members: bool = False
    namespace_from: int = 0


def _commonjs_target(stmt: "tree_sitter.Node", source: bytes) -> "tuple[str, str | None, tree_sitter.Node] | None":
    """``("whole", None, value)`` for ``module.exports = value`` and
    ``("named", key, value)`` for ``exports.key = value`` /
    ``module.exports.key = value`` (``exports['key']`` too), through a chain
    (``exports = module.exports = value``); else None."""
    expr = stmt.child(0)
    found: tuple[str, str | None] | None = None
    while expr is not None and expr.type == "assignment_expression":
        left = expr.child_by_field_name("left")
        if left is not None and _is_module_exports(left, source):
            found = ("whole", None)
        elif left is not None and left.type in ("member_expression", "subscript_expression"):
            obj = left.child_by_field_name("object")
            prop = left.child_by_field_name("property") or left.child_by_field_name("index")
            if obj is not None and prop is not None and (
                (obj.type == "identifier" and _node_text(obj, source) == "exports")
                or _is_module_exports(obj, source)
            ):
                key = _member_key(prop, source)
                found = ("named", key) if key is not None else None
        expr = expr.child_by_field_name("right")
    return (found[0], found[1], expr) if found is not None and expr is not None else None


def _commonjs_exported_values(root: "tree_sitter.Node", source: bytes) -> frozenset[int]:
    """The node ids of the object literals a top-level ``module.exports =
    {...}`` assigns (through a chain too, :func:`_commonjs_target`), a
    function value bound to one of their keys being exported (WI-tobuf part
    2), and of the functions a top-level ``module.exports = function () {}``
    or ``exports.k = () => {}`` assigns.

    By position, not by name: ``module.exports = { bar: function () {} }``
    exports that function, not a local ``function bar`` the file also
    declares, which the name ``bar`` would mark too
    (:func:`_mark_exported_symbols` matches names)."""
    found: set[int] = set()
    for stmt in root.children:
        if stmt.type != "expression_statement":
            continue
        target = _commonjs_target(stmt, source)
        if target is not None and (
            target[2].type in _JSTS_BOUND_FUNCTION_VALUES
            or (target[0] == "whole" and target[2].type == "object")
        ):
            found.add(target[2].id)
    return frozenset(found)


def _export_forms(tree: "tree_sitter.Tree", source: bytes) -> _ExportForms:
    """The file's re-exports and renamed exports (``_ExportForms``), read off
    its top-level statements the way ``_collect_exported_names`` reads the
    names it exports."""
    forms = _ExportForms(passed_on=[], passed_on_all=[], renamed=[])

    def _renamed(local: str, exported_as: str) -> None:
        if local != exported_as:
            forms.renamed.append((local, exported_as))

    for stmt in tree.root_node.children:
        if stmt.type == "expression_statement":
            target = _commonjs_target(stmt, source)
            if target is None:
                continue
            how, key, value = target
            forms.commonjs_members |= how == "named"
            if how == "whole" and value.type == "identifier":
                forms.commonjs_whole = _node_text(value, source)
            elif how == "whole" and value.type in _JSTS_BOUND_FUNCTION_VALUES:
                forms.commonjs_whole = _own_name(value, source) or JS_DEFAULT_EXPORT_NAME
            elif how == "whole" and value.type == "object":
                for prop in value.children:
                    pair_key = prop.child_by_field_name("key") if prop.type == "pair" else None
                    pair_value = prop.child_by_field_name("value") if prop.type == "pair" else None
                    if (
                        pair_key is not None and pair_value is not None
                        and pair_key.type == "property_identifier"
                        and pair_value.type == "identifier"
                    ):
                        _renamed(_node_text(pair_value, source), _node_text(pair_key, source))
            elif how == "named" and key is not None and value.type == "identifier":
                _renamed(_node_text(value, source), key)
            continue
        if stmt.type != "export_statement":
            continue
        specifier_node = stmt.child_by_field_name("source")
        specifier = (
            _node_text(specifier_node, source).strip("'\"") if specifier_node is not None else None
        )
        for child in stmt.children:
            if child.type == "namespace_export":
                forms.namespace_from += 1
            elif child.type == "*" and specifier is not None:
                forms.passed_on_all.append(specifier)
            elif child.type == "export_clause":
                for spec in child.children:
                    if spec.type != "export_specifier":
                        continue
                    name_node = spec.child_by_field_name("name")
                    alias_node = spec.child_by_field_name("alias")
                    if name_node is None:  # pragma: no cover - the grammar requires a name
                        continue
                    name = _node_text(name_node, source)
                    exported_as = _node_text(alias_node, source) if alias_node is not None else name
                    if specifier is not None:
                        forms.passed_on.append((specifier, name, exported_as))
                    else:
                        _renamed(name, exported_as)
    return forms


def _import_scopes(
    parsed_files: "list[_ParsedFile]", repo_root: Path,
    declarations: "dict[str, set[str]] | None" = None,
) -> "tuple[dict[str, ImportScope], dict[str, str]]":
    """What each file's imports bind: the table the shared call-resolution
    pass reads (ADR-0064, piece b), keyed by the file's repo-relative path;
    and, per such path, the absolute spelling this analyzer's symbols carry
    until the run relativises them.

    A module of the table is a FILE of the repository, spelled as its symbols'
    ``path`` is once relativised: the file the js-module linker's own
    ``SpecifierResolver`` says the specifier names (relative paths with
    extension and index probing, a directory's package entry, tsconfig /
    jsconfig and Vite aliases, workspace packages; one resolver for both
    callers), when it is a file this analyzer read. A binding to anything
    else (an npm package, a Node core module, a path that does not exist, a
    file no JS/TS parse produced) is left out: a name the table does not
    bind is, correctly, no declaration of the repository.

    - ``import {a as b} from './m'``, ``const {a: b} = require('./m')``:
      ``add_named(m, "a", alias="b")``.
    - ``import * as m from './m'``, ``const m = require('./m')``: the module
      object, ``add_namespace(m, "m")``.
    - ``import d from './m'``: the default export's VALUE, which is the
      declaration ``m``'s default names (``_file_defaults``):
      ``add_named(m, "f", alias="d")``. An anonymous default-export function
      is the symbol named ``default`` and is bound under that name; any other
      anonymous default (``export default 42``, ``export default class {}``)
      names no declaration and is left out.
    - ``const X = require('./m')`` where ``m`` assigns ``module.exports = X``
      a class or function it declares (``declarations``: each file's class
      and function names): the value is that declaration,
      ``add_named(m, "X", alias="X")``, as a default import's is. Any other
      ``require`` of a file is its module object.
    - What a file passes on (``_export_forms``), in ITS table:
      ``export {a as b} from './m'`` is ``add_reexport(m, "a",
      exported_as="b")``; ``export {default as b} from './m'`` names m's
      default declaration the same way; ``export * from './m'`` is
      ``add_reexport_all(m)``; a local binding exported under another name
      (``export {x as y}``, ``exports.y = x``, ``module.exports = {y: x}``) is
      ``add_reexport(<the file itself>, "x", exported_as="y")``. ``export * as
      ns from './m'`` is not recorded: the table has no form for a name that
      stands for another file's module object.
    A binding whose file does not declare the name is recorded as written;
    the shared lookup follows the file's re-exports from there
    (``type_visibility.declaring_files``). Every file read gets a
    table, an empty one too: its presence tells the linkers this analyzer
    hands its calls over. A Svelte / Vue component's ``<script>`` blocks
    share their file's table.
    """
    def relative(path: Path) -> str:
        try:
            return str(path.relative_to(repo_root))
        except ValueError:  # pragma: no cover - every file is found under the root
            return str(path)

    scopes: dict[str, ImportScope] = {}
    absolute: dict[str, str] = {}
    by_resolved: dict[Path, str] = {}
    forms: list[tuple[_ParsedFile, str, _ExportForms]] = []
    for pf in parsed_files:
        rel = relative(pf.path)
        scopes.setdefault(rel, ImportScope(
            module_kind=MODULES_ARE_FILES,
            # JS_BUILTIN_METHODS names go out marked ``stdlib_member_name``.
            library_names_screened=True,
        ))
        absolute[rel] = str(pf.path)
        by_resolved[pf.path.resolve()] = rel
        forms.append((pf, rel, pf.export_forms))
    specifiers = SpecifierResolver(repo_root)
    files: dict[tuple[Path, str], str | None] = {}

    def file_of(importer: Path, specifier: str) -> str | None:
        key = (importer.parent, specifier)
        if key not in files:
            resolved, _ = specifiers.resolve(str(importer), specifier)
            files[key] = by_resolved.get(resolved) if resolved is not None else None
        return files[key]

    commonjs_by_file, default_by_file = _file_defaults(forms, declarations or {})
    with_members = {rel for _pf, rel, exported in forms if exported.commonjs_members}
    for pf, rel, exported in forms:
        scope = scopes[rel]
        originals = pf.named_import_originals or {}
        for local, specifier in (pf.named_imports or {}).items():
            module = file_of(pf.path, specifier)
            if module is not None:
                scope.add_named(module, originals.get(local, local), alias=local)
        module_objects = pf.module_objects
        if pf.path.suffix in (".svelte", ".vue"):
            # A component's blocks are read without their module objects.
            module_objects = pf.component_module_objects
        required = pf.require_bindings or {}
        for alias, specifier in (pf.namespace_imports or {}).items():
            module = file_of(pf.path, specifier)
            if module is None:
                continue
            if alias in required and module in commonjs_by_file:
                # ``lib()`` is what ``module.exports`` was assigned, and
                # ``lib.extra()`` a function exported beside it.
                scope.add_named(module, commonjs_by_file[module], alias=alias)
                if module in with_members:
                    scope.add_namespace(module, alias)
            elif alias in module_objects:
                scope.add_namespace(module, alias)
            elif module in default_by_file:
                scope.add_named(module, default_by_file[module], alias=alias)
        for specifier, name, exported_as in exported.passed_on:
            module = file_of(pf.path, specifier)
            original = default_by_file.get(module or "") if name == "default" else name
            if module is not None and original is not None:
                scope.add_reexport(module, original, exported_as=exported_as)
        for specifier in exported.passed_on_all:
            module = file_of(pf.path, specifier)
            if module is not None:
                scope.add_reexport_all(module)
        for local, exported_as in exported.renamed:
            scope.add_reexport(rel, local, exported_as=exported_as)
    return scopes, absolute


def _file_defaults(
    forms: "list[tuple[_ParsedFile, str, _ExportForms]]",
    declarations: dict[str, set[str]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Per file (repo-relative path): the declaration ``module.exports = X``
    assigns (a class or function the file declares), and the name its
    default export stands for in its own table.

    The default, in order: the declaration ``export default`` names
    (``_ParsedFile.default_export``); a local binding exported ``as
    default``; a re-exported default (``export {default} from``, ``export
    {x as default} from``), which is the name ``default`` itself, recorded in
    the file's table as a re-export (``_import_scopes``); the CommonJS
    whole export, which is what an ES default import of a CommonJS module
    receives.
    """
    commonjs: dict[str, str] = {}
    defaults: dict[str, str] = {}
    for pf, rel, exported in forms:
        whole = exported.commonjs_whole
        if whole is not None and whole in declarations.get(rel, ()):
            commonjs[rel] = whole
        own = pf.default_export or next(
            (local for local, as_name in exported.renamed if as_name == "default"), None,
        )
        if own is None and any(as_name == "default" for _s, _n, as_name in exported.passed_on):
            own = "default"
        if own is not None:
            defaults.setdefault(rel, own)
    for rel, whole in commonjs.items():
        defaults.setdefault(rel, whole)
    return commonjs, defaults


@functools.lru_cache(maxsize=4096)
def _package_json_name(root: Path) -> str | None:
    """The ``name`` a directory's ``package.json`` declares, or None."""
    return own_package_name(root / "package.json")





# A dependency whose version spec points INTO the repo, not at a registry.
_IN_REPO_DEP_PROTOCOLS = ("workspace:", "file:", "link:", "portal:")


def _js_package_name(specifier: str) -> str:
    """``@scope/pkg/sub`` -> ``@scope/pkg``; ``pkg/sub`` -> ``pkg``."""
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


class _JsPackageIndex:
    """``package.json`` facts for the import-bound-base test (WI-pivap):
    per package root its declared dependencies, and the set of package NAMES
    the repo itself defines (workspace packages are in-repo)."""

    def __init__(self, file_paths: "list[Path]") -> None:
        self._deps: dict[Path, dict[str, str]] = {}
        self.in_repo_names: set[str] = set()
        for path in file_paths:
            root = nearest_package_root(path)
            while root is not None and root not in self._deps:
                self._deps[root] = self._read(root)
                root = nearest_package_root(root.parent) if root.parent != root else None

    def _read(self, root: Path) -> dict[str, str]:
        try:
            data = json.loads((root / "package.json").read_text(errors="ignore"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        if isinstance(data.get("name"), str):
            self.in_repo_names.add(data["name"])
        deps: dict[str, str] = {}
        for key in ("dependencies", "devDependencies", "peerDependencies"):
            section = data.get(key)
            if isinstance(section, dict):
                deps.update({k: str(v) for k, v in section.items()})
        return deps

    def declared(self, file_path: Path, package: str) -> str | None:
        """The version spec the nearest declaring package.json gives ``package``."""
        root = nearest_package_root(file_path)
        while root is not None:
            spec = self._deps.get(root, {}).get(package)
            if spec is not None:
                return spec
            root = nearest_package_root(root.parent) if root.parent != root else None
        return None


def _bare_specifier_is_external(
    specifier: str, file_path: Path, index: _JsPackageIndex,
) -> bool:
    """True only on POSITIVE evidence that ``specifier`` names an external
    package (WI-pivap): a Node core module, or a package the importing
    package.json declares from a registry that the repo does not define.

    A relative path, a workspace package, or an undeclared bare specifier (a
    tsconfig path alias such as ``@/models`` looks exactly like one) is not
    shown external, and keeps the name resolution.
    """
    if specifier.startswith((".", "/")):
        return False
    if is_node_core_module(specifier):
        return True
    package = _js_package_name(specifier)
    if package in index.in_repo_names:
        return False
    spec = index.declared(file_path, package)
    return spec is not None and not spec.startswith(_IN_REPO_DEP_PROTOCOLS)


def _same_package_candidate(
    file_path: Path,
    func_name: str,
    symbols_by_name: dict[str, list["Symbol"]],
) -> "Symbol | None":
    """Prefer same-package symbol when multiple packages define the same name.

    When ``symbols_by_name[func_name]`` has multiple candidates, picks the one
    whose file lives under the same npm package root (nearest ``package.json``
    ancestor) as *file_path*.  Returns None if there's only one candidate, if
    no package root is found, or if no candidate matches.
    """
    candidates = symbols_by_name.get(func_name)
    if not candidates or len(candidates) < 2:
        return None

    pkg_root = nearest_package_root(file_path)
    if pkg_root is None:
        return None

    pkg_root_str = str(pkg_root)
    for candidate in candidates:
        if candidate.path.startswith(pkg_root_str):
            return candidate

    return None


def _is_cross_package(file_path: Path, target_path: str) -> bool:
    """Check if *target_path* is in a different npm package than *file_path*.

    Returns True when both paths have package.json ancestors and those
    ancestors differ.  Returns False when either path lacks a package.json
    ancestor (can't determine package boundary) or when both are in the
    same package.
    """
    src_root = nearest_package_root(file_path)
    if src_root is None:
        return False
    target = Path(target_path)
    dst_root = nearest_package_root(target)
    if dst_root is None:
        return False
    return src_root != dst_root


# Built-in method names that must not be bound by name alone.  These are
# methods on Array, Map, Set, Object, etc. that appear on virtually every JS
# object.  A call of one on a receiver this analyzer cannot type is reported
# with the stub fact ``stdlib_member_name``, which makes the shared
# single-holder name linker (ADR-0064) leave it unresolved.  Without it,
# `items.forEach(cb)` resolves to a user-defined class that happens to
# define `forEach`, inflating its in-degree and corrupting centrality.
# Analogous to Rust's _RUST_GENERIC_TRAIT_METHODS blocklist.
JS_BUILTIN_METHODS: frozenset[str] = frozenset({
    # Array methods
    "push", "pop", "shift", "unshift", "splice", "slice",
    "concat", "join", "reverse", "sort", "indexOf", "lastIndexOf",
    "find", "findIndex", "includes", "every", "some",
    "filter", "map", "reduce", "reduceRight", "flat", "flatMap",
    "fill", "copyWithin", "entries", "keys", "values",
    "forEach", "at",
    # Map/Set methods
    "get", "set", "has", "delete", "clear", "add",
    # Object methods
    "hasOwnProperty", "toString", "valueOf", "toJSON",
    "toLocaleString",
    # Promise methods
    "then", "catch", "finally",
    # EventEmitter (handled by event sourcing linker)
    "emit", "on", "once", "off", "addListener", "removeListener",
    "addEventListener", "removeEventListener",
    # String methods
    "trim", "split", "replace", "match", "search", "startsWith",
    "endsWith", "padStart", "padEnd", "repeat", "substring",
    "charAt", "charCodeAt", "normalize",
    # Iterator / generator
    "next", "return", "throw",
    # Console / logging — ubiquitous methods that resolve to wrong targets
    # (e.g., this.logger.warn() → test file's warn:method)
    "log", "warn", "error", "info", "debug", "trace",
})

# JavaScript built-in constructor and global function names.
# Calls like `Number(x)`, `String(x)`, `Boolean(x)` are type conversions,
# not calls to user-defined functions.  Skip these during call resolution
# to prevent false-positive edges to user-defined components that shadow
# built-in names (e.g., a React component named `Number`).
JS_BUILTIN_NAMES: set[str] = {
    # Primitives / wrapper constructors
    "Number", "String", "Boolean", "Symbol", "BigInt",
    # Structural types
    "Object", "Array", "Function", "RegExp", "Date",
    # Error hierarchy
    "Error", "TypeError", "RangeError", "ReferenceError", "SyntaxError",
    "URIError", "EvalError",
    # Collections
    "Map", "Set", "WeakMap", "WeakSet",
    # Async / promise
    "Promise",
    # Typed arrays
    "ArrayBuffer", "DataView", "Int8Array", "Uint8Array",
    "Uint8ClampedArray", "Int16Array", "Uint16Array",
    "Int32Array", "Uint32Array", "Float32Array", "Float64Array",
    "BigInt64Array", "BigUint64Array",
    # Other globals
    "JSON", "Math", "Reflect", "Proxy", "Intl",
    # Global functions
    "parseInt", "parseFloat", "isNaN", "isFinite",
    "encodeURI", "encodeURIComponent", "decodeURI", "decodeURIComponent",
    "setTimeout", "setInterval", "clearTimeout", "clearInterval",
    "console", "require",
}

# Browser/runtime globals that may be called as ``obj.method()`` without an
# explicit import, so the io-boundaries layer can tag the resulting
# unresolved-call edges. Constructor-style globals (WebSocket, XMLHttpRequest,
# EventSource, BroadcastChannel) are deliberately absent: they are ``new``'d
# first and reach io-boundaries through the instance path (INV-misup).
# See WI-pinop / WI-banaf / WI-vurop.
#
# THIS SET IS HAND-MAINTAINED AND CAN DRIFT FROM THE CATALOGUE. A catalogued
# global missing here sends every ``<global>.<m>()`` call to the ``external``
# sentinel, ADR-0051's marker for *unreachable to the catalogue* -- for
# ``process``, every one of its catalogue rows (WI-kikar). The neighbouring
# ``_derive_js_constructor_types`` derives its set FROM the catalogue for
# exactly this reason, and this one cannot yet do the same: the catalogue does
# not record which of its modules are GLOBALS (``process``, ``performance``)
# and which require an import (``fs``, ``dns``, ``os``, ``child_process``),
# and that distinction is the whole content of this set.
# ADDING A ROW FOR A NEW GLOBAL MEANS ADDING THE NAME HERE TOO.
JS_KNOWN_GLOBALS: frozenset[str] = frozenset({
    "console",        # logging (console.log/info/warn/error/debug/trace)
    "localStorage",   # fs_read/fs_write (getItem, setItem, removeItem, clear)
    "sessionStorage", # fs_read/fs_write (same methods)
    "document",       # env_read (cookie, location, referrer attributes; DOM methods)
    "navigator",      # net_send / env_read (sendBeacon, userAgent, geolocation)
    "window",         # net_send / env_read (fetch, location, navigator, screen)
    "Deno",           # Deno runtime (readFile, writeFile, connect, listen, ...)
    "caches",         # Service Worker CacheStorage (open, match, has, keys)
    "indexedDB",      # Browser IndexedDB (open, databases)
    # Node globals — no import required, which is what Case 3b is for (WI-kikar).
    "process",        # ipc_recv/ipc_send (on, send), host_info_read (hrtime,
                      # uptime, getuid, memoryUsage), env_write (chdir),
                      # ipc_recv (openStdin)
    "performance",    # host_info_read (now); Node 16+ and browsers
    "Date",           # host_info_read (now, parse). Also constructed: see
                      # JS_KNOWN_GLOBAL_CONSTRUCTIONS and the exemption in
                      # ``_derive_js_constructor_types``.
    "Intl",           # host_info_read (Collator, DateTimeFormat, NumberFormat
                      # called without ``new``). Its types' constructions:
                      # JS_KNOWN_GLOBAL_CONSTRUCTIONS.
})

# Globals a ``new`` expression constructs for which a catalogue row names the
# CONSTRUCTION itself, under the constructor's own name as its module, the way
# ``JS_KNOWN_GLOBAL_CALLS`` does for a bare call:
#   Date      host_info_read (io_primitives/javascript.yaml, module Date,
#             functions [Date]: ``new Date()`` samples the clock)
#   Function  code_execution sink (taint_sinks/code_execution.yaml, module
#             Function, functions [Function]: ``new Function(code)``)
#   Intl.*    host_info_read (io_primitives/javascript.yaml, module
#             Intl.DateTimeFormat, functions [DateTimeFormat], and so on):
#             a construction written THROUGH the global ``Intl``, under the
#             dotted name the catalogue keys it by. These take the host's
#             locale, and ``DateTimeFormat`` its time zone.
# A class of the repository or an import of that name takes precedence: only a
# construction that resolves to neither reaches this set. Any other global's
# construction keeps the ``external`` sentinel (``new Map()``,
# ``new window.WebSocket()``, ``new Intl.Locale(tag)``), and is named by a
# type backend's index when one is on.
JS_KNOWN_GLOBAL_CONSTRUCTIONS: frozenset[str] = frozenset({
    "Date", "Function",
    "Intl.Collator", "Intl.DateTimeFormat", "Intl.DisplayNames", "Intl.DurationFormat",
    "Intl.ListFormat", "Intl.NumberFormat", "Intl.PluralRules", "Intl.RelativeTimeFormat",
    "Intl.Segmenter",
})

#: Names of the global object itself. A member written on one IS the global
#: of that name (``window.Date`` is ``Date``), where a member of any other
#: global (``Intl.Collator``) is that namespace's.
JS_GLOBAL_OBJECTS: frozenset[str] = frozenset({"window", "globalThis", "self", "global"})


def _derive_js_constructor_types() -> dict[str, str]:
    """``{constructor name: catalogue module}`` for every ``new``-able receiver type.

    A receiver bound by construction (``ws = new WebSocket(u)``) holds only
    the bare constructor name in ``var_types``; this map is what carries it
    to the io-boundary layer, so the rows keyed on ``WebSocket``,
    ``XMLHttpRequest``, ``EventSource`` and ``BroadcastChannel`` -- the whole
    XHR egress surface among them -- are reachable (INV-misup). Derived from
    the catalogue rather than listed here, the way ``py.py`` derives ``EXTERNAL_CONSTRUCTOR_TYPES``,
    so a row added tomorrow is reachable without a code change.

    A bare PascalCase module (``WebSocket``) keys on its own name; a dotted one
    (``net.Socket``, ``dgram.Socket``) keys on the class leaf under its
    namespace and is matched at the ``new ns.Class()`` site, where the
    namespace import supplies the module. A leaf claimed by two modules is
    withheld -- ``Socket`` belongs to both ``net`` and ``dgram``, so the
    namespace decides, never the leaf.
    """
    from hypergumbo_core.io_boundary import load_catalog

    # A KNOWN GLOBAL that happens to be PascalCase (``Deno``) is a namespace
    # receiver the Case-3b path already handles, not something ``new``-ed.
    modules = {
        p.module for p in load_catalog("javascript").primitives
        if p.kind == "method" and p.module and p.module[:1].isupper()
        # ``Date`` is both: a namespace receiver (``Date.now()``) and a type
        # whose instances carry rowed methods (``d.getHours()``).
        and (p.module not in JS_KNOWN_GLOBALS or p.module in JS_KNOWN_GLOBAL_CONSTRUCTIONS)
    }
    dotted = {
        p.module for p in load_catalog("javascript").primitives
        if p.kind == "method" and p.module and "." in p.module
        and p.module.rsplit(".", 1)[1][:1].isupper()
    }
    derived = {m: m for m in modules}
    for m in dotted:
        derived[m] = m
    return derived


#: ``{constructor key: module}`` -- see :func:`_derive_js_constructor_types`.
JS_CONSTRUCTOR_TYPES: dict[str, str] = _derive_js_constructor_types()


def _derive_js_assignable_rows() -> dict[str, frozenset[str]]:
    """``{catalogue module: property names it rows}`` for method-kind rows.

    A handler REGISTRATION (``ws.onmessage = h``) is a property assignment,
    and the emitter needs to know which properties on a catalogued receiver
    are worth an edge (WI-dosuh). Emitting for every property write
    would put plain data assignments (``ws.binaryType = 'arraybuffer'``) into
    the graph as ``calls`` edges, asserting a call that never happens; asking
    the catalogue instead means the emitted set IS the matchable set, so the
    construct adds reach without adding false positives.

    DERIVED, NOT LISTED, for the reason :func:`_derive_js_constructor_types`
    is: a row added to ``javascript.yaml`` tomorrow becomes reachable with no
    code change here, and a row REMOVED stops being emitted. ``WebSocket``
    deliberately has no ``onopen`` / ``onerror`` rows (connection-lifecycle
    callbacks carrying no peer data; INV-nular), and a hand-listed set could
    quietly re-add them.

    THE SHIPPED CATALOGUE, THOUGH, NOT A RUNTIME ONE. This is evaluated once
    at import, so a project-local OVERLAY row (ADR-0047) is not emitted for,
    even though ``io-boundaries`` would classify it if an edge existed. The
    same is true of ``_derive_js_constructor_types`` beside it, so the two
    agree; it is a limit of both (WI-gajat).

    NOT FILTERED TO HANDLER-SHAPED NAMES. ``WebSocket.send`` is method-kind
    and assignable in principle (``ws.send = wrapper``), which is
    monkey-patching rather than registration -- but the catalogue is the thing
    that knows what the row means, and a second name-shape heuristic here
    would be a rule the catalogue could not correct.
    """
    from hypergumbo_core.io_boundary import load_catalog

    rows: dict[str, set[str]] = {}
    for p in load_catalog("javascript").primitives:
        if p.kind == "method" and p.module and p.name:
            rows.setdefault(p.module, set()).add(p.name)
    return {m: frozenset(n) for m, n in rows.items()}


#: ``{module: catalogued property names}`` -- see :func:`_derive_js_assignable_rows`.
JS_ASSIGNABLE_ROWS: dict[str, frozenset[str]] = _derive_js_assignable_rows()


def _named_receiver_module(
    obj_name: str,
    var_types: dict[str, str],
    var_ctor_modules: dict[str, str],
) -> str | None:
    """The catalogue module a NAMED receiver carries, or ``None``.

    THE ONE PLACE THIS LOOKUP LIVES, because two constructs need it: the
    member-call cascade (``ws.send(x)``) and the handler-assignment branch
    (``ws.onmessage = h``). Two copies of the same two-step rule could drift
    and let a receiver resolve for a call and not for an assignment on the
    very next line.

    THE TWO STEPS, in order. A receiver bound by construction is already in
    ``var_ctor_modules`` (INV-misup). A receiver whose type was DECLARED --
    a TypeScript parameter or annotation -- sits in ``var_types`` holding a
    bare class name, and is promoted here when that name is a catalogued
    constructor: java's INV-vugon rule, the declaration is evidence. The
    promotion is a WRITE into ``var_ctor_modules`` and is deliberately kept,
    so the second and later uses of the same receiver skip the lookup.

    Returns ``None`` for a project class or an unknown library class, which is
    what keeps a fictional module out of the slot.
    """
    if obj_name not in var_ctor_modules and var_types.get(obj_name) in JS_CONSTRUCTOR_TYPES:
        var_ctor_modules[obj_name] = JS_CONSTRUCTOR_TYPES[var_types[obj_name]]
    return var_ctor_modules.get(obj_name)

# Bare global functions (called as ``fn(...)``, not ``obj.fn(...)``) that the
# io-boundary catalog recognises. ``fetch`` is the global network primitive
# (Node 18+ and browsers); unlike the JS_KNOWN_GLOBALS member receivers it is
# invoked directly, so it needs its own emission path. Resolution to an
# intra-repo or imported ``fetch`` takes precedence — only a truly-global bare
# ``fetch()`` reaches this set (history: WI-zavad).
JS_KNOWN_GLOBAL_CALLS: frozenset[str] = frozenset({
    "fetch",          # net_send (catalog: module fetch, functions [fetch])
    # code_execution sink (taint_sinks/code_execution.yaml, module eval,
    # functions [eval]; WI-nokab, ADR-0060). Not an I/O primitive; io-boundaries
    # has no row for it, so this edge changes taint and call-graph coverage only.
    "eval",
})

# HTTP methods recognized as route handlers (Express, Fastify, Koa, etc.)
# Note: Express-style route detection uses function calls (app.get, router.post) rather
# than decorators. These are matched via UsageContext (ADR-3aaa), which
# enables YAML patterns for call-based frameworks.
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}

# Known router/app receiver names for route detection (ADR-3aaa)
# Only calls like app.get(), router.post(), etc. are treated as routes.
# This prevents false positives from test mocks like fetchMock.get().
ROUTER_RECEIVER_NAMES = {"app", "router", "express", "server", "fastify", "koa"}

# Use find_child_by_field from base.py (imported above)
_find_child_by_field = find_child_by_field


def _regex_pattern_hashed(pattern: str) -> str:
    """A regex pattern with each whitespace character, and each ``/``, written
    as the escape that matches it (``a b`` -> ``a\\x20b``; ``\\ `` and ``\\/`` are
    the same characters), so ``layout_free`` cannot respace it, nor read a
    ``/*`` or ``//`` in it as a comment (see :func:`_jsts_hashed_text`)."""
    out: list[str] = []
    index = 0
    while index < len(pattern):
        ch = pattern[index]
        if ch == "\\" and index + 1 < len(pattern):
            index += 1
            if not pattern[index].isspace() and pattern[index] != "/":
                out.append(ch + pattern[index])
                index += 1
                continue
            ch = pattern[index]  # an identity escape of the character after it
        if ch.isspace() or ch == "/":
            code = ord(ch)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(ch)
        index += 1
    return "".join(out)


#: A type node whose first child is this operator opens with it, the one a
#: formatter writes when it puts one member per line (see :func:`_jsts_hashed_text`).
_LEADING_OPERATOR_TYPES = {"intersection_type": "&", "union_type": "|"}
#: A node that can hold a parameter's default value, and the field holding it:
#: a TypeScript parameter (``x: number = 5``), a JavaScript one or an element
#: of a destructuring pattern (``x = 5``, ``[a = 1]``), a property of an object
#: pattern (``{ a = 1 }``).
_DEFAULT_VALUE_FIELDS = {
    "required_parameter": "value",
    "optional_parameter": "value",
    # A type parameter's default type (``<K = string>``): hashed as its
    # presence, as a value parameter's default is (WI-pumut).
    "type_parameter": "value",
    "assignment_pattern": "right",
    "object_assignment_pattern": "right",
}
#: What a default value is hashed as (:func:`_jsts_hashed_text`).
_DEFAULT_VALUE_HASHED = "..."
#: The tokens that put a type after them: a type annotation's ``:``, an
#: optional or mapped member's ``?:`` / ``-?:`` / ``+?:``, a conditional
#: type's ``:``.
_TS_TYPE_COLONS = frozenset({":", "?:", "-?:", "+?:"})
#: The parameter kinds a type predicate's subject is counted among.
_TS_PARAMETER_TYPES = ("required_parameter", "optional_parameter")


def _ts_predicate_subject_position(predicate: "tree_sitter.Node", name: str) -> Optional[int]:
    """The position, among the parameters of the function (or function type,
    method or call signature) ``predicate`` types the result of, of the
    parameter named ``name``: the subject of ``x is T`` / ``asserts x``.
    None when no parameter has the name (``this`` is none)."""
    owner = predicate.parent
    while owner is not None and owner.child_by_field_name("parameters") is None:
        owner = owner.parent
    if owner is None:
        return None  # pragma: no cover - a predicate types a callable's result
    parameters = owner.child_by_field_name("parameters")
    position = 0
    for parameter in parameters.named_children if parameters is not None else []:
        if parameter.type not in _TS_PARAMETER_TYPES:
            continue
        pattern = parameter.child_by_field_name("pattern")
        if pattern is not None and pattern.type == "identifier" and pattern.text == name.encode():
            return position
        position += 1
    return None


def _ts_parameter_mark_edits(parameter: "tree_sitter.Node") -> list[tuple[int, int, str]]:
    """The edits that write a typed outer parameter's optional mark ``?`` or
    rest mark ``...`` before its type too: ``x?: T`` -> ``x?: ?T``,
    ``...xs: T[]`` -> ``...xs: ...T[]``, ``{ a }?: O`` -> ``{ a }?: ?O``.
    The mark beside the name is left: the normalizer drops it with the name.

    The names-first normalizer keeps a typed parameter's text after its
    ``:`` and drops the rest, the marks with the name, so without these
    edits ``f(x?: number)`` would hash like ``f(x: number)`` and
    ``f(...xs: T[])`` like ``f(xs: T[])``. Written before the type, a mark
    is hashed in a function type's spelling, the one an interface's method
    member hashes (:func:`_ts_function_parameter_type`), and
    :func:`_jsts_parameter_patterns` normalizes the type behind it as an
    unmarked one. An untyped parameter (``x?``, ``...xs``) has no type to
    write a mark before: the normalizer hashes it whole, marks included, so
    it gets no edit."""
    annotation = parameter.child_by_field_name("type")
    if annotation is None:
        return []
    type_node = next(c for c in annotation.children if c.is_named)
    pattern = parameter.child_by_field_name("pattern")
    marks = [child for child in parameter.children if child.type == "?"]
    if pattern is not None and pattern.type == "rest_pattern":
        marks += [child for child in pattern.children if child.type == "..."]
    return [(type_node.start_byte, type_node.start_byte, mark.type) for mark in marks]


def _ts_parameter_decorators(parameter: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The decorators of a TYPED outer parameter, which its hashed text
    leaves out (WI-jizos): ``@Up({ t: 'jpeg' }) file?: F`` hashes as
    ``file?: F``.

    The names-first normalizer keeps a typed parameter's text after its
    first ``:`` and drops what precedes it, which drops a decorator with
    the name only while its arguments hold no ``:``. In
    ``@Args({ name: 'id' })`` or ``@Up('a:b')`` the cut falls inside the
    decorator, and the decorator's tail and the parameter's own name would
    be hashed; so the decorators are left out first. An untyped
    parameter is hashed whole, decorator included, and keeps it."""
    if parameter.child_by_field_name("type") is None:
        return []
    return [child for child in parameter.children if child.type == "decorator"]


def _jsts_hashed_text(
    node: "tree_sitter.Node", source: bytes, *, outer_parameter: bool = False,
) -> str:
    """``node``'s text as the typed stable id hashes it: the displayed text
    but for what is not an identity input (a default value) and for what
    ``layout_free`` (core, language-blind) cannot tell from layout and the
    syntax tree can.

    - ``outer_parameter``: ``node`` is a parameter of the callable whose
      signature is hashed, and its optional or rest mark is written before
      its type (:func:`_ts_parameter_mark_edits`). A parameter
      of a function type inside it already hashes that spelling. A typed
      one's decorators are left out (:func:`_ts_parameter_decorators`).
    - A parameter's default value is written ``...``, at any depth of the
      parameter (``x: number = 5`` -> ``x: number = ...``, ``{ a = 1 } = {}``
      -> ``{ a = ... } = ...``). A caller calls ``f(x = 5)`` and
      ``f(x = 6)`` alike, so they are one function; that the parameter HAS
      a default stays hashed, as Python hashes ``=…``.

    - The ``&`` that opens an intersection written one member per line
      (``x:\\n  & A\\n  & B``, an ``intersection_type`` whose first child is the
      ``&``) is left out: it is the type ``A & B``. ``layout_free`` drops a
      leading union ``|`` but cannot drop a ``&``: Rust's ``(\\n &self`` is a
      reference. Likewise the ``|`` that opens a union (``union_type``):
      ``layout_free`` drops it only after ``( < [ { , : =``, and prettier also
      writes one after a function type's ``=>`` and a conditional type's ``?``.
    - Whitespace inside a regex literal (a decorator's argument on an
      untyped parameter, the one place a regex is hashed) is meaning, and
      ``layout_free`` reads ``/`` as punctuation, so each whitespace character
      of the pattern is written as its escape (:func:`_regex_pattern_hashed`):
      ``/a b/`` and ``/a  b/`` stay apart, in any layout of the signature. A
      pattern that spells the escape itself (``/a\\x20b/``) is the same regex
      and hashes alike. A ``/`` in the pattern is written ``\\x2f`` too, so no
      ``/*`` or ``//`` in a regex reads as a comment.
    - A comment is not code: each ``comment`` node is written as one space.
    - A space is written after a type's ``:`` (``{a:T}``, ``[a:T]``,
      ``-?:T``) and before and after a conditional type's (``? C: D``) where
      the source has none. ``layout_free`` spaces the hash
      alike anyway; the space is for the import rewrite
      (``canonical_type_names``), which reads a name right before a ``:``
      as a label and one right after a ``:`` as no type name: without the
      space it would leave ``C`` of ``A extends B ? C: D`` and ``T`` of
      ``{a:T}`` as written in one layout and write them through the file's
      imports in the other.
    - A type predicate's subject (``x is T``, ``asserts x``) is written as
      the position of the parameter it names, ``#0 is T``
      (:func:`_ts_predicate_subject_position`): renaming the
      parameter moves nothing, and which parameter is narrowed stays.
      ``this is T`` is kept.

    None occurs in a text that had no marked or decorated typed outer parameter, no default value, no type predicate, no
    ``:`` without a space after it (or, in a conditional type, before it), no
    leading ``&`` or ``|``, no comment and no whitespace or ``/`` in a regex, so every other
    hashed text is the displayed one, byte for byte.
    """
    edits = _ts_parameter_mark_edits(node) if outer_parameter else []
    dropped = _ts_parameter_decorators(node) if outer_parameter else []
    edits += [(decorator.start_byte, decorator.end_byte, "") for decorator in dropped]
    dropped_ids = {decorator.id for decorator in dropped}
    pending = [node]
    while pending:
        current = pending.pop()
        if current.id in dropped_ids:
            continue
        if current.type in ("type_predicate", "asserts"):
            subject = (current.child_by_field_name("name") if current.type == "type_predicate"
                       else next((c for c in current.children if c.type == "identifier"), None))
            position = (_ts_predicate_subject_position(current, _node_text(subject, source))
                        if subject is not None and subject.type == "identifier" else None)
            if subject is not None and position is not None:
                edits.append((subject.start_byte, subject.end_byte, f"#{position}"))
        if current.type in _TS_TYPE_COLONS and current.parent is not None:
            if current.parent.type == "conditional_type" and not source[current.start_byte - 1:current.start_byte].isspace():
                edits.append((current.start_byte, current.start_byte, " "))
            if not source[current.end_byte:current.end_byte + 1].isspace():
                edits.append((current.end_byte, current.end_byte, " "))
        default_field = _DEFAULT_VALUE_FIELDS.get(current.type)
        default = current.child_by_field_name(default_field) if default_field else None
        if default is not None:
            edits.append((default.start_byte, default.end_byte, _DEFAULT_VALUE_HASHED))
            pending.extend(c for c in current.children if c.id != default.id)
            continue
        if current.type == "comment":
            edits.append((current.start_byte, current.end_byte, " "))
            continue
        if current.type == "regex_pattern":
            edits.append((current.start_byte, current.end_byte,
                          _regex_pattern_hashed(_node_text(current, source))))
            continue
        if current.type in _LEADING_OPERATOR_TYPES and current.children[0].type == _LEADING_OPERATOR_TYPES[current.type]:
            lead = current.children[0]
            edits.append((lead.start_byte, lead.end_byte, ""))
        pending.extend(current.children)
    if not edits:
        return _node_text(node, source)
    parts: list[str] = []
    pos = node.start_byte
    for start, end, replacement in sorted(edits):
        parts += [source[pos:start].decode("utf-8", errors="replace"), replacement]
        pos = end
    parts.append(source[pos:node.end_byte].decode("utf-8", errors="replace"))
    return "".join(parts)


def _extract_jsts_signature(
    node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """Extract function signature from a JS/TS function node.

    Returns a signature string like "(x: number, y: string): boolean" for TS
    or "(x, y)" for JS. None if extraction fails.

    Args:
        node: A tree-sitter function_declaration, arrow_function, or method node.
        source: Source bytes of the file.
        hashed: The text the typed stable id hashes (:func:`_jsts_hashed_text`)
            instead of the displayed one.
    """
    text = _jsts_hashed_text if hashed else _node_text
    # Find parameters - node type depends on function type
    params_node = None
    return_type_node = None

    if node.type == "function_declaration":
        params_node = _find_child_by_field(node, "parameters")
        return_type_node = _find_child_by_field(node, "return_type")
    elif node.type == "arrow_function":
        # Arrow functions: (params) => body or param => body
        params_node = _find_child_by_field(node, "parameters")
        if not params_node:  # pragma: no cover
            # Single parameter without parens: x => x
            params_node = _find_child_by_field(node, "parameter")
        return_type_node = _find_child_by_field(node, "return_type")
    elif node.type in (
        "method_definition", "function", "function_expression",
        "generator_function_declaration", "generator_function",
    ):
        # ``function`` / ``function_expression`` cover both anonymous and named
        # function expressions used as values — e.g. Express route handlers
        # ``app.get('/x', function h(req, res) {})`` (INV-golap).
        # ``generator_function_declaration`` (``function* g() {}``) and
        # ``generator_function`` (``const g = function*() {}``) carry the same
        # ``parameters``/``return_type`` fields (WI-zavad).
        params_node = _find_child_by_field(node, "parameters")
        return_type_node = _find_child_by_field(node, "return_type")
    else:
        return None  # pragma: no cover

    if not params_node:
        return None  # pragma: no cover

    # Build parameter list
    param_strs: list[str] = []
    for child in params_node.children:
        if child.type in ("required_parameter", "optional_parameter"):
            # TypeScript: name: type or name?: type
            param_strs.append(_jsts_hashed_text(child, source, outer_parameter=True)
                              if hashed else _node_text(child, source))
        elif child.type == "identifier":
            # JavaScript: just the name
            param_strs.append(_node_text(child, source))
        elif child.type == "assignment_pattern":
            # Default parameter: x = 5, {a = 1} = {}. The pattern is the left
            # field, read whole (a cut at the text's first "=" would read
            # {a = 1, b = 2} = {} as "{a = ..."). The default shows as
            # "..."; the hashed text writes every default value so.
            left = child.child_by_field_name("left")
            if hashed or left is None:
                param_strs.append(text(child, source))
            else:
                param_strs.append(f"{_node_text(left, source)} = {_DEFAULT_VALUE_HASHED}")
        elif child.type in ("object_pattern", "array_pattern"):
            # A JavaScript destructured parameter: {a, b}, [c, d] (dropped,
            # {a, b} and {a, b, e} would hash alike).
            param_strs.append(text(child, source))
        elif child.type == "rest_pattern":
            # Rest parameter: ...args
            param_strs.append(text(child, source))

    # Handle single parameter arrow functions (x => x without parens)
    if node.type == "arrow_function" and not param_strs and params_node.type == "identifier":  # pragma: no cover
        param_strs.append(_node_text(params_node, source))

    sig = "(" + ", ".join(param_strs) + ")"

    # Add return type for TypeScript
    if return_type_node:
        # Return type includes the ": Type" or just "Type"
        ret_text = text(return_type_node, source)
        if not ret_text.startswith(":"):
            ret_text = f": {ret_text}"
        sig += ret_text

    return sig


#: What follows a function or constructor type's parameter list: its ``=>``.
_TS_FUNCTION_ARROW_RE = re.compile(r"\s*=>")
#: A function-type parameter's name and its ``:``, with the ``...`` before a
#: rest parameter's name and the ``?`` after an optional one's.
_TS_FUNCTION_PARAMETER_NAME_RE = re.compile(
    r"(?P<rest>\.\.\.)?\s*(?P<name>[A-Za-z_$][\w$]*)\s*(?P<optional>\?)?\s*:\s*")
#: What follows a destructuring pattern that stands in a parameter's name.
_TS_AFTER_PATTERN_RE = re.compile(r"\s*(?P<optional>\?)?\s*:\s*")
_TS_PATTERN_CLOSERS = {"{": "}", "[": "]"}


def _ts_pattern_end(part: str) -> int:
    """The index of the bracket closing the destructuring pattern ``part``
    starts with (``{ a, b }: O``, ``[a = ...]``), or -1 when ``part`` starts
    with none. A string (a quoted key) is skipped."""
    if part[:1] not in _TS_PATTERN_CLOSERS:
        return -1
    depth = 0
    index = 0
    while index < len(part):
        ch = part[index]
        if ch in "\"'`":
            close = part.find(ch, index + 1)
            index = len(part) if close < 0 else close + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1  # pragma: no cover - an unclosed pattern does not parse


def _ts_function_parameter_type(part: str) -> str:
    """One parameter of a function type without its name: ``x: number`` ->
    ``number``, ``...xs: number[]`` -> ``...number[]``, ``x?: number`` ->
    ``?number`` (a rest or optional parameter is another type than a plain
    one, so the marker stays), a destructuring pattern ``{ a, b }: O`` -> ``O``.
    ``this: W`` is kept: it types ``this`` and names no parameter."""
    match = _TS_FUNCTION_PARAMETER_NAME_RE.match(part)
    if match is not None:
        if match.group("name") == "this":
            return part
        return (match.group("rest") or "") + (match.group("optional") or "") + part[match.end():]
    end = _ts_pattern_end(part)
    after = _TS_AFTER_PATTERN_RE.match(part, end + 1) if end >= 0 else None
    return (after.group("optional") or "") + part[after.end():] if after else part


#: Stands for an untyped destructuring pattern in a declaration's parameter
#: list while the shared names-first normalizer splits the list at commas and
#: a parameter at its first ``:`` (:func:`_jsts_parameter_patterns`): it holds
#: neither, nor a bracket, a quote or a character a source text can hold.
_TS_PATTERN_STAND_IN = "\x00{}\x00"
#: The marks an optional or rest parameter's type opens with in a hashed
#: signature (:func:`_ts_parameter_mark_edits`).
_TS_PARAMETER_MARKS = ("...", "?")


def _jsts_parameter_patterns(
    signature: str, type_params: list[str] | None = None,
) -> tuple[str, list[str]]:
    """``signature`` with each destructured or marked parameter of its own list
    made safe for :func:`~hypergumbo_core.analyze.base.normalize_signature_names_first`,
    and the hashed texts it stood in for.

    The shared normalizer splits a parameter list at its commas (a ``{`` that
    opens a parameter is a Dart group there, whose commas split) and takes a
    parameter's text after its first ``:`` as its type: left to it, ``{a: x}``
    would hash ``x}`` (losing the key a caller writes) and a typed
    ``{a, b}: O`` would hash ``{ a`` and ``O`` (its first bound names in, its
    last out).

    Each pattern is replaced by a stand-in (``_TS_PATTERN_STAND_IN``) that
    the normalizer reads as a parameter's name, and the caller puts the
    pattern back. So:

    - a TYPED pattern (``{ a, b }: O``, ``[a]?: T``, ``...[a]: T[]``) hashes
      its type alone (the text after the stand-in's ``:``): a typed parameter
      hashes its type, not the names it binds, as a typed parameter's name is
      left out and as a pattern in a function type is
      (:func:`_ts_function_parameter_type`);
    - an UNTYPED pattern (``{ a: x, b = ... }``, ``[c, d] = ...``) is the
      parameter's only description, as an untyped parameter's name is, and
      is hashed whole: keys, bound names and nesting, each default ``...``.

    A parameter whose type opens with an optional or rest mark (written
    there by :func:`_ts_parameter_mark_edits`: ``x?: ?T``, ``...xs: ...T[]``)
    is stood in for whole by its hashed text, the mark before the type as
    the normalizer writes the type alone (``?`` + ``normalize_type(T)``):
    the normalizer cuts a qualifier off a type's head only, and
    ``?ns.Foo`` would keep the ``ns.`` that ``ns.Foo`` loses.
    """
    from hypergumbo_core.analyze.base import find_matching_paren, normalize_type

    close = find_matching_paren(signature, 0)
    if close < 0:
        return signature, []  # pragma: no cover - a hashed signature opens its list
    inner = signature[1:close]
    patterns: list[str] = []
    out: list[str] = []
    pos = 0
    for parameter in _ts_split_parameters(inner):
        start = inner.find(parameter, pos)
        out.append(inner[pos:start])
        pos = start + len(parameter)
        rest = "..." if parameter.startswith("...") else ""
        body = parameter[len(rest):].lstrip()
        end = _ts_pattern_end(body)
        if end >= 0:
            parameter = rest + _TS_PATTERN_STAND_IN.format(len(patterns)) + body[end + 1:]
            patterns.append(body[:end + 1])
        colon = parameter.find(":")
        typed = parameter[colon + 1:].strip() if colon >= 0 else ""
        mark = next((m for m in _TS_PARAMETER_MARKS if typed.startswith(m)), None)
        if mark is not None:
            parameter = _TS_PATTERN_STAND_IN.format(len(patterns))
            patterns.append(mark + normalize_type(typed[len(mark):], type_params))
        out.append(parameter)
    out.append(inner[pos:])
    return f"({''.join(out)}){signature[close + 1:]}", patterns


def _ts_split_parameters(inner: str) -> list[str]:
    """A TypeScript parameter list split at its top-level commas, a brace
    always a bracket: the shared split reads a ``{`` that starts a parameter
    as a group bracket (Dart's named parameters) and splits a destructuring
    pattern ``{ a, b }: O`` at its comma."""
    from hypergumbo_core.analyze.base import split_params_top_level

    masked = inner.replace("{", "(").replace("}", ")")
    parts: list[str] = []
    pos = 0
    for part in split_params_top_level(masked):
        start = masked.find(part, pos)
        parts.append(inner[start:start + len(part)])
        pos = start + len(part)
    return parts


def _ts_is_object_type_member_list(text: str, open_at: int, _close: int) -> bool:
    """Whether the group opening at ``text[open_at]`` stands directly in an
    object type's braces: a method, call or construct signature's parameter
    list (``{ m(x: T): R }``, ``{ (x: T): R }``, ``{ new (x: T): R }``), a
    function type written without ``=>``. A parenthesized
    type there (``{ a: (A | B) }``) holds no ``name:`` part, so the
    function-type rule writes it as it was."""
    from hypergumbo_core.analyze.base import innermost_open_bracket

    brace = innermost_open_bracket(text, open_at)
    return brace >= 0 and text[brace] == "{"


def _jsts_without_function_type_names(
    text: str, *, declaration: bool = False, member: bool = False,
) -> str:
    """``text`` (a TypeScript type, or a signature when ``declaration``) with
    each function or constructor type's parameter names left out:
    ``(x: number) => void`` reads ``(number) => void``, at any depth
    (:func:`_ts_function_parameter_type`,
    :func:`~hypergumbo_core.analyze.base.drop_function_type_parameter_names`),
    and so does an object type's method, call or construct signature
    (:func:`_ts_is_object_type_member_list`). A declaration's
    default value reaches here as ``...`` (:func:`_jsts_hashed_text`), so no
    value is read as a type.

    ``member``: the declaration is an interface's method member, whose own
    parameters are written as a function type's are (``x?: T`` -> ``?T``):
    it is the method signature of an object type, and callers of ``I.m``
    write none of its names."""
    from hypergumbo_core.analyze.base import (
        drop_arrow_function_type_parameter_names,
        find_matching_paren,
    )

    def drop(t: str) -> str:
        return drop_arrow_function_type_parameter_names(
            t, _TS_FUNCTION_ARROW_RE, _ts_function_parameter_type, split=_ts_split_parameters,
            also=_ts_is_object_type_member_list)

    close = find_matching_paren(text, 0) if declaration else -1
    if close < 0:
        return drop(text)
    inner = text[1:close]
    out: list[str] = []
    pos = 0
    for parameter in _ts_split_parameters(inner):
        start = inner.find(parameter, pos)
        out += [inner[pos:start], drop(_ts_function_parameter_type(parameter) if member else parameter)]
        pos = start + len(parameter)
    out.append(inner[pos:])
    return f"({''.join(out)})" + drop(text[close + 1:])


def normalize_jsts_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a JS/TS signature for typed stable_id (spec §6 typed tier).

    A function type's parameter names are left out of every type in it
    (:func:`_jsts_without_function_type_names`). A
    destructured parameter is hashed as its type when it has one, else whole
    (:func:`_jsts_parameter_patterns`). A typed parameter's
    optional or rest mark is hashed before its type (``?T``, ``...T``;
    :func:`_ts_parameter_mark_edits`)."""
    from hypergumbo_core.analyze.base import normalize_signature_names_first
    patterns: list[str] = []
    if signature:
        signature = _jsts_without_function_type_names(signature, declaration=True)
        signature, patterns = _jsts_parameter_patterns(signature, type_params)
    normalized = normalize_signature_names_first(signature, type_params, return_sep=":")
    if normalized is None:
        return None  # pragma: no cover - a list _jsts_parameter_patterns read is one the normalizer reads
    for index, pattern in enumerate(patterns):
        normalized = normalized.replace(_TS_PATTERN_STAND_IN.format(index), pattern)
    return normalized



def _jsts_callable_hashed(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """What a JS/TS callable's typed stable_id hashes beside its name and
    scope: its normalized signature (:func:`normalize_jsts_signature`), or
    ``None`` when it does not normalize.

    The callable's own type-parameter clause is hashed in front, each type
    parameter written as its position with its bound
    (``normalize_with_type_parameters``, the path Java, Groovy, Kotlin,
    Scala, Swift and C# take too; WI-pumut):
    ``f<T extends string>(x: T): T`` hashes ``<$0 extends string>($0):$0``,
    so two overloads that differ only in a bound do not tie and renaming
    ``T`` moves no id. A type parameter's default is hashed as its presence
    (``<K = ...>``: the clause is read by :func:`_jsts_hashed_text`, which
    writes a value parameter's default so). A callable without a clause
    hashes its normalized signature alone.

    The one reader for the callable's own id and for its label in the scope
    chain of what it declares (:func:`_jsts_callable_label`), so the two
    cannot disagree."""
    return normalize_with_type_parameters(
        normalize_jsts_signature, _extract_jsts_signature(node, source, hashed=True), node, source,
        clause_text=_jsts_hashed_text,
    )


def _extract_jsts_return_type_name(signature: str | None) -> str | None:
    """Extract simple return type name from a JS/TS function signature.

    Parses signatures like "(x: number): MyClass" and returns "MyClass".
    Only handles simple (non-generic) return types — returns None for
    complex types like "Promise<X>", "X | Y", "X[]", etc.

    The return type in JS/TS signatures appears after "):" at the end,
    unlike Python which uses " -> ".

    Args:
        signature: Function signature string from Symbol.signature.

    Returns:
        The simple class name if found, None otherwise.
    """
    if not signature:
        return None
    # Find the closing paren, then look for ": ReturnType" after it
    paren_idx = signature.rfind(")")
    if paren_idx < 0:
        return None
    after_paren = signature[paren_idx + 1:].strip()
    if not after_paren.startswith(":"):
        return None
    ret_part = after_paren[1:].strip()
    # Only handle simple names (identifiers), not generics or unions
    if ret_part and ret_part.isidentifier():
        return ret_part
    return None


def _extract_param_types(
    node: "tree_sitter.Node", source: bytes
) -> dict[str, str]:
    """Extract parameter name -> type mapping from a function declaration.

    This enables type inference for method calls on parameters, e.g.:
        function process(client: Client) {
            client.send();  // resolves to Client.send
        }

    Only works for TypeScript code with explicit type annotations.

    Returns:
        Dict mapping parameter names to their type names (simple name only).
    """
    param_types: dict[str, str] = {}

    # Find parameters node - structure varies by function type
    params_node = None
    if node.type in (
        "function_declaration",
        "generator_function_declaration",
        "generator_function",
    ):
        # WI-zavad: typed params of generators feed method-call resolution in
        # the generator body (parity with ``function_declaration``).
        params_node = _find_child_by_field(node, "parameters")
    elif node.type == "arrow_function":
        params_node = _find_child_by_field(node, "parameters")
    elif node.type in ("method_definition", "function"):
        params_node = _find_child_by_field(node, "parameters")

    if not params_node:
        return param_types

    for child in params_node.children:
        if child.type in ("required_parameter", "optional_parameter"):
            param_name = None
            param_type = None

            for subchild in child.children:
                if subchild.type == "identifier" and param_name is None:
                    param_name = _node_text(subchild, source)
                elif subchild.type == "type_annotation":
                    # type_annotation contains type_identifier or other type nodes
                    for type_child in subchild.children:
                        if type_child.type == "type_identifier":
                            param_type = _node_text(type_child, source)
                            break
                        elif type_child.type == "generic_type":  # pragma: no cover
                            # Extract base type from generic: Array<T> -> Array
                            for gc in type_child.children:
                                if gc.type == "type_identifier":
                                    param_type = _node_text(gc, source)
                                    break
                            break

            if param_name and param_type:
                param_types[param_name] = param_type

    return param_types


def _jsx_route_extra_meta(
    component_name: str | None,
    lazy_import_map: dict[str, str],
) -> dict[str, Any]:
    """What a JSX Route marker carries beyond the route factory's own keys.

    If the component is a React.lazy() wrapper, ``lazy_import`` names the
    module it loads, so the route can be traced through to it.
    """
    if component_name and component_name in lazy_import_map:
        return {"lazy_import": lazy_import_map[component_name]}
    return {}


def _collect_react_lazy_declaration(
    node: "tree_sitter.Node",
    source: bytes,
    lazy_map: dict[str, str],
) -> None:
    """Collect React.lazy(() => import('./path')) variable declarations.

    Detects both ``React.lazy(...)`` and ``lazy(...)`` forms (the latter when
    lazy is imported directly: ``import { lazy } from 'react'``).

    Populates lazy_map with variable_name → import_path mappings so that
    JSX route detection can annotate routes with lazy_import metadata.

    Handles:
    - ``const Foo = React.lazy(() => import('./Foo'))``
    - ``const Foo = lazy(() => import('./Foo'))``
    - Both ``variable_declarator`` nodes and ``lexical_declaration`` parents
    """
    # We want variable_declarator nodes: const Foo = React.lazy(...)
    declarators: list["tree_sitter.Node"] = []
    if node.type == "variable_declarator":
        declarators.append(node)
    elif node.type == "lexical_declaration":
        for child in node.children:
            if child.type == "variable_declarator":
                declarators.append(child)

    for decl in declarators:
        var_name = None
        call_node = None
        for child in decl.children:
            if child.type == "identifier":
                var_name = _node_text(child, source)
            elif child.type == "call_expression":
                call_node = child

        if var_name is None or call_node is None:
            continue

        # Check if the call is React.lazy(...) or lazy(...)
        fn_node = call_node.children[0] if call_node.children else None
        if fn_node is None:  # pragma: no cover - call_expression always has function node
            continue

        is_lazy = False
        if fn_node.type == "member_expression":
            text = _node_text(fn_node, source)
            if text == "React.lazy":
                is_lazy = True
        elif fn_node.type == "identifier":
            if _node_text(fn_node, source) == "lazy":
                is_lazy = True

        if not is_lazy:
            continue

        # Extract the dynamic import path from the arrow function argument:
        # React.lazy(() => import('./path'))
        args_node = None
        for child in call_node.children:
            if child.type == "arguments":
                args_node = child
                break

        if args_node is None:  # pragma: no cover - call_expression always has arguments
            continue

        # The argument should be an arrow function containing import()
        for arg in args_node.children:
            if arg.type == "arrow_function":
                import_path = _extract_lazy_import_path(arg, source)
                if import_path:
                    lazy_map[var_name] = import_path
                break


def _detect_jsx_route(
    node: "tree_sitter.Node", source: bytes,
) -> tuple[str | None, str | None]:
    """Detect React Router <Route path="..." /> JSX elements.

    Returns (route_path, component_name) if the node is a Route JSX element
    with a path attribute, else (None, None).

    Supported patterns:
    - <Route path="/users" element={<Users />} />
    - <Route path="/users" component={Users} />
    - <Route path="/users">...</Route>
    - <Route path="/" />  (index route)

    The tag name must be exactly "Route" (case-sensitive). The path attribute
    must have a string value. The component name is extracted from the element
    or component prop if present.
    """
    # Handle both self-closing and opening elements
    if node.type == "jsx_self_closing_element":
        tag_node = node
    elif node.type == "jsx_element":
        # Get the opening tag
        tag_node = None
        for child in node.children:
            if child.type == "jsx_opening_element":
                tag_node = child
                break
        if tag_node is None:  # pragma: no cover - valid JSX always has opening tag
            return None, None
    else:
        return None, None  # pragma: no cover - only called for JSX node types

    # tag_node is non-None on every reachable path above (self-closing → node;
    # jsx_element → the guarded opening tag); narrow it for the .children scans.
    assert tag_node is not None
    # Check the tag name is "Route"
    tag_name = None
    for child in tag_node.children:
        if child.type == "identifier":
            tag_name = _node_text(child, source)
            break
        elif child.type == "member_expression":
            # e.g., ReactRouter.Route
            tag_name = _node_text(child, source)
            if tag_name and tag_name.endswith(".Route"):
                tag_name = "Route"
            break

    if tag_name != "Route":
        return None, None

    # Extract path and component/element attributes
    route_path = None
    component_name = None

    for child in tag_node.children:
        if child.type != "jsx_attribute":
            continue

        attr_name = None
        attr_value = None
        # Only accept path values from string literals (INV-dogif gap 4).
        # `<Route path={someVar}>` resolves the JSX expression to the identifier
        # *name*, not its runtime value — emitting that as route_path produces
        # a junk entry in routes.txt. Track the source so we can keep accepting
        # identifiers for component-shaped attrs (element/component/render)
        # while rejecting them for path.
        attr_value_from_string = False
        for attr_child in child.children:
            if attr_child.type == "property_identifier":
                attr_name = _node_text(attr_child, source)
            elif attr_child.type == "string":
                attr_value = _node_text(attr_child, source).strip("'\"")
                attr_value_from_string = True
            elif attr_child.type == "jsx_expression":
                # {<Users />} or {Users}
                for expr_child in attr_child.children:
                    if expr_child.type == "jsx_self_closing_element":
                        # <Users /> — extract tag name
                        for jsx_child in expr_child.children:
                            if jsx_child.type == "identifier":
                                attr_value = _node_text(jsx_child, source)
                                break
                    elif expr_child.type == "identifier":
                        attr_value = _node_text(expr_child, source)

        if attr_name == "path" and attr_value is not None and attr_value_from_string:
            route_path = attr_value
        # React Router v5's render-prop is a component-shaped attr alongside
        # element/component (v6 dropped render, but legacy codebases still
        # ship it; INV-dogif gap 3).
        elif attr_name in ("element", "component", "render") and attr_value is not None:
            component_name = attr_value

    if route_path is None:
        return None, None

    return route_path, component_name


def _detect_create_browser_router(
    node: "tree_sitter.Node",
    source: bytes,
) -> list[tuple[str, str | None, dict[str, str | None]]]:
    """Detect createBrowserRouter/createRoutesFromElements route config objects.

    Parses call expressions like:
        createBrowserRouter([
            { path: "/", element: <Root /> },
            { path: "/users", element: <Users />, children: [...] },
            { path: "/lazy", lazy: () => import("./LazyPage") },
            { path: "/data", loader: loadData, action: saveData },
        ])

    Returns a list of (route_path, component_name, extra_meta) tuples.
    extra_meta may contain 'loader_ref', 'action_ref', and 'lazy_import'.
    """
    if node.type != "call_expression":  # pragma: no cover
        return []

    # Check the function name
    func_name = None
    args_node = None
    for child in node.children:
        if child.type == "identifier":
            func_name = _node_text(child, source)
        elif child.type == "arguments":
            args_node = child

    if func_name not in ("createBrowserRouter", "createRoutesFromElements",
                         "createHashRouter", "createMemoryRouter"):
        return []
    if args_node is None:  # pragma: no cover
        return []

    # Find the array argument
    routes: list[tuple[str, str | None, dict[str, str | None]]] = []
    for arg in args_node.children:
        if arg.type == "array":
            _extract_route_objects(arg, source, "", routes)
            break

    return routes


def _extract_lazy_import_path(
    node: "tree_sitter.Node",
    source: bytes,
) -> str | None:
    """Extract the import path from a lazy route function.

    Handles patterns like:
        lazy: () => import('./Page')
        lazy: () => import("./components/Dashboard")

    Traverses the arrow function body to find a dynamic import() call
    and extracts its string argument.
    """
    # The value node for a lazy property is typically an arrow_function
    # containing a call_expression with import()
    nodes_to_check = [node]
    while nodes_to_check:
        current = nodes_to_check.pop()
        if current.type == "call_expression":
            # Check if it's import('...')
            for child in current.children:
                if child.type == "import":
                    # Found dynamic import — extract string argument
                    for arg_child in current.children:
                        if arg_child.type == "arguments":
                            for a in arg_child.children:
                                if a.type == "string":
                                    return _node_text(a, source).strip("'\"")
        for child in current.children:
            nodes_to_check.append(child)
    return None


def _extract_route_objects(
    array_node: "tree_sitter.Node",
    source: bytes,
    parent_path: str,
    routes: list[tuple[str, str | None, dict[str, str | None]]],
) -> None:
    """Recursively extract route path/component from route config objects.

    Handles nested children arrays for path composition. Also extracts
    loader, action, and lazy properties from React Router v6.4+ route
    config objects.

    Each entry in routes is (full_path, component_name, extra_meta) where
    extra_meta may contain 'loader_ref', 'action_ref', and 'lazy_import'.

    Routes come out parent first, then its children, then the parent's next
    sibling; the nested arrays are walked with a stack of their own, so a
    configuration nested thousands deep is no ``RecursionError``.
    """
    pending: list[tuple[Iterator["tree_sitter.Node"], str]] = [
        (iter(array_node.children), parent_path),
    ]
    while pending:
        children, parent_path = pending[-1]
        child = next(children, None)
        if child is None:
            pending.pop()
            continue
        if child.type != "object":
            continue

        path = None
        component = None
        children_array = None
        loader_ref = None
        action_ref = None
        lazy_import = None

        for prop in child.children:
            if prop.type != "pair":
                continue
            key_node = None
            value_node = None
            for pc in prop.children:
                if pc.type in ("property_identifier", "string"):
                    if key_node is None:
                        key_node = pc
                    else:
                        value_node = pc
                elif key_node is not None:
                    value_node = pc

            if key_node is None or value_node is None:  # pragma: no cover
                continue

            key = _node_text(key_node, source).strip("'\"")
            if key == "path":
                # Only accept path values from string literals (INV-dogif
                # gap 5). {path: someVar, ...} would otherwise emit a Route
                # node whose route_path is the variable's identifier text — a
                # junk entry in routes.txt. Dynamic paths can't be resolved
                # statically; skip emission to match the JSX-side behavior.
                if value_node.type == "string":
                    path = _node_text(value_node, source).strip("'\"")
            elif key == "element":
                # Extract component name from JSX: <Users /> → "Users"
                component = _extract_component_from_jsx(value_node, source)
            elif key == "Component":  # pragma: no cover - React Router v6.4+ lazy
                component = _node_text(value_node, source)
            elif key == "children" and value_node.type == "array":
                children_array = value_node
            elif key == "loader":
                loader_ref = _node_text(value_node, source)
            elif key == "action":
                action_ref = _node_text(value_node, source)
            elif key == "lazy":
                lazy_import = _extract_lazy_import_path(value_node, source)

        extra_meta: dict[str, str | None] = {}
        if loader_ref is not None:
            extra_meta["loader_ref"] = loader_ref
        if action_ref is not None:
            extra_meta["action_ref"] = action_ref
        if lazy_import is not None:
            extra_meta["lazy_import"] = lazy_import

        if path is not None:
            full_path = parent_path.rstrip("/") + "/" + path.lstrip("/") if parent_path else path
            routes.append((full_path, component, extra_meta))
            if children_array is not None:
                pending.append((iter(children_array.children), full_path))
        elif children_array is not None:  # pragma: no cover - layout route (no path)
            # Layout route (no path) — children inherit parent path
            pending.append((iter(children_array.children), parent_path))


def _extract_component_from_jsx(
    node: "tree_sitter.Node",
    source: bytes,
) -> str | None:
    """Extract component name from a JSX element node.

    Given <Users /> or <UserDetail />, returns "Users" or "UserDetail".
    """
    if node.type in ("jsx_self_closing_element", "jsx_element"):
        for child in node.children:
            if child.type == "identifier":
                return _node_text(child, source)
            if child.type == "jsx_opening_element":  # pragma: no cover
                for subchild in child.children:
                    if subchild.type == "identifier":
                        return _node_text(subchild, source)
    # Try nested JSX expression: {<Users />}
    if node.type == "jsx_expression":  # pragma: no cover
        for child in node.children:
            result = _extract_component_from_jsx(child, source)
            if result:
                return result
    return None  # pragma: no cover - non-JSX element nodes


def _find_route_path_in_chain(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Find route path from a .route('/path') call in a chained expression.

    Traverses up the call chain looking for router.route('/path') patterns.
    Used for Express chained routes like: router.route('/').post(handler)

    Args:
        node: A member_expression node (the callee of an HTTP method call)
        source: Source bytes for text extraction

    Returns:
        The route path if found, else None
    """
    # Walk up the member_expression chain looking for .route('/path')
    current = node
    while current is not None:
        # Look for call_expression that might be .route('/path')
        if current.type == "call_expression":
            # Check if this is a .route() call
            for child in current.children:
                if child.type == "member_expression":
                    for subchild in child.children:
                        if subchild.type == "property_identifier":
                            if _node_text(subchild, source).lower() == "route":
                                # Found .route() - extract path from arguments
                                for args_child in current.children:
                                    if args_child.type == "arguments":
                                        for arg in args_child.children:
                                            if arg.type == "string":
                                                return _node_text(arg, source).strip("'\"")
        # Move to parent or nested call in member_expression
        if current.type == "member_expression":
            for child in current.children:
                if child.type == "call_expression":
                    current = child
                    break
            else:
                current = None  # pragma: no cover
        elif current.type == "call_expression":
            for child in current.children:
                if child.type == "member_expression":
                    current = child
                    break
            else:
                current = None  # pragma: no cover
        else:
            current = None  # pragma: no cover
    return None  # pragma: no cover


def _get_receiver_name(member_expr: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the receiver (object) name from a member_expression.

    For 'app.get()', returns 'app'.
    For 'router.route("/path").get()', returns 'router' (traverses chain).
    For 'fetchMock.get()', returns 'fetchMock'.

    Returns None if the receiver cannot be determined.

    A chain is as long as the source writes it (``p.then(..).then(..)``, a
    builder), so the walk down it is a loop, not a recursion.
    """
    node: "tree_sitter.Node | None" = member_expr
    while node is not None:
        inner = None
        # Get the object part of the member_expression (first child before '.')
        for child in node.children:
            if child.type == "identifier":
                return _node_text(child, source).lower()
            elif child.type == "call_expression":
                # Chained call: router.route('/path').get()
                # Go on into the call's callee to find the root receiver
                inner = next((c for c in child.children if c.type == "member_expression"), None)
                if inner is not None:
                    break
            elif child.type == "member_expression":  # pragma: no cover
                # Nested member: express.Router().get()
                inner = child
                break
        node = inner
    return None


def _detect_route_call(node: "tree_sitter.Node", source: bytes) -> tuple[str | None, str | None]:
    """Detect if a call_expression is an Express-style route registration.

    Returns (http_method, route_path) if this is a route call, else (None, None).

    Supported patterns:
    - app.get('/path', handler)
    - router.post('/path', handler)
    - app.delete('/path', handler)
    - router.route('/path').get(handler)  (chained syntax)
    - router.route('/path').post(handler).get(handler)  (multiple chained)

    The call must be of form <receiver>.<http_method>('/path', ...) where:
    - receiver is in ROUTER_RECEIVER_NAMES (app, router, express, server, fastify, koa)
    - http_method is get, post, put, patch, delete, head, or options

    This prevents false positives from test mocks like fetchMock.get().
    """
    if node.type != "call_expression":  # pragma: no cover
        return None, None

    # Find the callee (member_expression) and arguments
    callee_node = None
    args_node = None
    for child in node.children:
        if child.type == "member_expression":
            callee_node = child
        elif child.type == "arguments":
            args_node = child

    if callee_node is None or args_node is None:
        return None, None

    # Validate the receiver is a known router/app name (ADR-3aaa)
    receiver_name = _get_receiver_name(callee_node, source)
    if receiver_name not in ROUTER_RECEIVER_NAMES:
        return None, None

    # Get the method name from the member_expression
    method_name = None
    for child in callee_node.children:
        if child.type == "property_identifier":
            method_name = _node_text(child, source).lower()
            break

    if method_name not in HTTP_METHODS:
        return None, None

    # Extract the route path from the first argument (should be a string)
    route_path = None
    for child in args_node.children:
        if child.type == "string":
            # Remove quotes
            route_path = _node_text(child, source).strip("'\"")
            break

    # If no path in arguments, check for chained .route('/path') syntax
    if route_path is None:
        route_path = _find_route_path_in_chain(callee_node, source)

    # No string path found — not a route registration. In Express, route
    # handlers always require a path argument. Calls like NestJS
    # app.get(AppService) (DI lookup) have no string path and should not
    # be detected as routes.
    if route_path is None:
        return None, None

    # Return uppercase HTTP method for consistency with other analyzers
    return method_name.upper() if method_name else None, route_path


def _route_options_websocket(call: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a route registration's options object says ``websocket:
    true``: ``fastify.get('/ws', { websocket: true }, handler)``, the
    ``@fastify/websocket`` route, a WebSocket upgrade of a GET (WI-rikum
    part 1). Read off any object argument, by an identifier or string key;
    ``websocket: false`` and a computed value say nothing.

    The route records it as its transport, ``route_protocol: websocket``,
    and keeps its method ``GET``: the method names the marker and its
    stable id (``make_route_stable_id``), and the transport changes
    neither."""
    args = call.child_by_field_name("arguments")
    for arg in args.named_children if args is not None else ():
        if arg.type != "object":
            continue
        for pair in arg.named_children:
            if pair.type != "pair":
                continue
            value = pair.child_by_field_name("value")
            if _jsts_pair_key_name(pair, source) == "websocket" and value is not None and value.type == "true":
                return True
    return False


#: The meta a route registered with ``{ websocket: true }`` adds
#: (:func:`_route_options_websocket`): the registered ``route_protocol`` key,
#: which ``routes.route_of`` reads before the method.
_WEBSOCKET_ROUTE_META: dict[str, str] = {"route_protocol": "websocket"}


def _find_route_handler_in_call(
    node: "tree_sitter.Node", source: bytes
) -> tuple["tree_sitter.Node | None", str | None, bool]:
    """Find the handler function in an Express-style route call.

    Looks for function_expression, arrow_function, or external handler references
    (member_expression or identifier) as the last argument.

    Returns (handler_node, handler_name, is_external) where:
    - handler_node: The AST node of the handler
    - handler_name: Name of the handler (for external refs like 'userController.createUser')
    - is_external: True if handler is an external reference, False if inline function
    """
    if node.type != "call_expression":  # pragma: no cover
        return None, None, False

    for child in node.children:
        if child.type == "arguments":
            # Collect all non-comma arguments
            args = [arg for arg in child.children if arg.type not in (",", "(", ")")]
            if not args:  # pragma: no cover
                return None, None, False

            # Check for inline function handlers first (anywhere in args)
            for arg in args:
                # ``generator_function`` covers Koa-v1-style generator handlers
                # (``app.use(function*(){})``) — WI-zavad parity so an inline
                # generator route handler is not silently dropped.
                if arg.type in ("function_expression", "function", "generator_function"):
                    return arg, None, False
                if arg.type == "arrow_function":
                    return arg, None, False

            # If no inline handler, the last argument might be an external handler
            # Pattern: router.post('/path', middleware, userController.createUser)
            last_arg = args[-1]

            # External handler as member expression: userController.createUser
            if last_arg.type == "member_expression":
                handler_name = _node_text(last_arg, source)
                return last_arg, handler_name, True

            # External handler as identifier: createUser
            if last_arg.type == "identifier":
                handler_name = _node_text(last_arg, source)
                return last_arg, handler_name, True

    return None, None, False  # pragma: no cover


def _extract_express_usage_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
    line_offset: int = 0,
    symbol_by_position: dict[tuple[str, int, int], Symbol] | None = None,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Express-style route calls.

    Creates UsageContext records that capture how handler functions are used
    in app.get(), router.post(), etc. calls. These are matched against YAML
    patterns in the enrichment phase.

    Args:
        tree: The parsed tree-sitter tree
        source: Source file bytes
        file_path: Path to the source file
        symbol_by_name: Lookup table for symbols by name
        line_offset: Line offset for Svelte/Vue script blocks
        symbol_by_position: Lookup table for symbols by (path, line, col) - enables
            linking inline handlers to their Symbol objects

    Returns:
        List of UsageContext records for Express route patterns.
    """
    contexts: list[UsageContext] = []

    for node in _nodes_of(tree.root_node, _CALL_EXPRESSIONS, nodes):

        http_method, route_path = _detect_route_call(node, source)
        if not http_method:
            continue

        # Find the handler in this route call
        handler_node, handler_name, is_external = _find_route_handler_in_call(node, source)
        if not handler_node:  # pragma: no cover
            continue

        # Try to resolve handler to a symbol reference
        handler_ref = None
        if handler_name and handler_name in symbol_by_name:
            # External handler - look up by name
            handler_ref = symbol_by_name[handler_name].id
        elif handler_node and symbol_by_position:
            # Inline handler - look up by position
            # The Symbol was created at the handler node's position
            handler_line = handler_node.start_point[0] + 1 + line_offset
            handler_col = handler_node.start_point[1]
            position_key = (str(file_path), handler_line, handler_col)
            if position_key in symbol_by_position:
                handler_ref = symbol_by_position[position_key].id

        # Get the receiver name (app, router, express, etc.)
        # _detect_route_call requires a member_expression callee, so one always exists
        receiver_name = None
        for child in node.children:  # pragma: no branch
            if child.type == "member_expression":  # pragma: no branch
                receiver_name = _get_receiver_name(child, source)
                break

        # Build the full call name (e.g., "app.get", "router.post")
        call_name = f"{receiver_name}.{http_method.lower()}" if receiver_name else http_method.lower()

        span = Span(
            start_line=node.start_point[0] + 1 + line_offset,
            end_line=node.end_point[0] + 1 + line_offset,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

        # Normalize route path
        normalized_path = route_path if route_path and route_path.startswith("/") else f"/{route_path}" if route_path else "/"

        ctx = UsageContext.create(
            kind="call",
            context_name=call_name,
            position="args[last]",  # Handler is typically last argument
            path=str(file_path),
            span=span,
            symbol_ref=handler_ref,
            metadata={
                "route_path": normalized_path,
                "http_method": http_method,
                "handler_name": handler_name,
                "receiver": receiver_name,
                "is_external_handler": is_external,
            },
        )
        contexts.append(ctx)

    return contexts


def _extract_object_properties(
    node: "tree_sitter.Node", source: bytes
) -> dict[str, str | None]:
    """Extract key-value pairs from a JavaScript object literal.

    Handles:
    - Regular properties: { method: 'GET', path: '/users' }
    - Shorthand properties: { method, path }
    - Function values: { handler: function() {} }

    Returns a dict of property names to their string values (or None for complex values).
    """
    properties: dict[str, str | None] = {}

    if node.type != "object":  # pragma: no cover
        return properties

    for child in node.children:
        if child.type == "pair":
            # Regular property: key: value
            # Key is before the colon, value is after
            key_node = None
            value_node = None
            seen_colon = False
            for pair_child in child.children:
                if pair_child.type == ":":
                    seen_colon = True
                elif not seen_colon:
                    # Before colon: this is the key
                    if pair_child.type in ("property_identifier", "string"):
                        key_node = pair_child
                else:
                    # After colon: this is the value
                    if pair_child.type not in (",", ):
                        value_node = pair_child

            if key_node:
                key = _node_text(key_node, source)
                if key.startswith(("'", '"')):  # pragma: no cover
                    key = key[1:-1]

                # Extract value based on type
                if value_node:
                    if value_node.type == "string":
                        val = _node_text(value_node, source)
                        properties[key] = val[1:-1] if len(val) >= 2 else val
                    elif value_node.type == "identifier":
                        properties[key] = _node_text(value_node, source)
                    elif value_node.type == "member_expression":
                        # Member access like this.getAllStrategies —
                        # extract the property name for handler resolution.
                        prop_id = None
                        for me_child in value_node.children:
                            if me_child.type == "property_identifier":
                                prop_id = _node_text(me_child, source)
                        properties[key] = prop_id or _node_text(value_node, source)
                    elif value_node.type in ("function_expression", "arrow_function"):
                        # For inline functions, record a special marker
                        properties[key] = "<inline_function>"
                    else:  # pragma: no cover
                        properties[key] = None  # Complex value

        elif child.type == "shorthand_property_identifier":
            # Shorthand: { method } -> method: method
            name = _node_text(child, source)
            properties[name] = name

    return properties


def _extract_hapi_usage_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Hapi server.route() calls.

    Hapi uses config objects for routing:
    - server.route({ method: 'GET', path: '/users', handler: getUsersHandler })
    - server.route([{ method: 'GET', path: '/' }, { method: 'POST', path: '/' }])

    Args:
        tree: The parsed tree-sitter tree
        source: Source file bytes
        file_path: Path to the source file
        symbol_by_name: Lookup table for symbols defined in this file
        line_offset: Line offset for embedded script blocks

    Returns:
        List of UsageContext records for Hapi route patterns.
    """
    contexts: list[UsageContext] = []

    for node in _nodes_of(tree.root_node, _CALL_EXPRESSIONS, nodes):

        # Check if this is a server.route() or server.routes() call
        func_node = None
        for child in node.children:
            if child.type == "member_expression":
                func_node = child
                break

        if not func_node:
            continue

        # Check for .route or .routes method
        method_name = None
        receiver_name = None
        for child in func_node.children:
            if child.type == "property_identifier":
                method_name = _node_text(child, source)
            elif child.type == "identifier":
                receiver_name = _node_text(child, source)
            elif child.type == "member_expression":  # pragma: no cover
                receiver_name = _node_text(child, source)

        if method_name not in ("route", "routes"):
            continue

        # Find arguments
        args_node = None
        for child in node.children:
            if child.type == "arguments":
                args_node = child
                break

        if not args_node:  # pragma: no cover
            continue

        # Extract route configs from arguments
        route_configs: list[dict[str, str | None]] = []

        for arg in args_node.children:
            if arg.type == "object":
                # Single route config: { method, path, handler }
                props = _extract_object_properties(arg, source)
                if props.get("path") or props.get("method"):
                    route_configs.append(props)
            elif arg.type == "array":
                # Array of route configs: [{ ... }, { ... }]
                for elem in arg.children:
                    if elem.type == "object":
                        props = _extract_object_properties(elem, source)
                        if props.get("path") or props.get("method"):
                            route_configs.append(props)

        # Create UsageContext for each route config
        for config in route_configs:
            route_path = config.get("path")
            http_method = config.get("method")
            handler_name = config.get("handler")

            # Skip if no useful info
            if not route_path and not http_method:  # pragma: no cover
                continue

            # Try to resolve handler to a symbol reference
            handler_ref = None
            if handler_name and handler_name != "<inline_function>" and handler_name in symbol_by_name:
                handler_ref = symbol_by_name[handler_name].id

            call_name = f"{receiver_name}.{method_name}" if receiver_name else method_name

            span = Span(
                start_line=node.start_point[0] + 1 + line_offset,
                end_line=node.end_point[0] + 1 + line_offset,
                start_col=node.start_point[1],
                end_col=node.end_point[1],
            )

            # Normalize route path
            normalized_path = route_path if route_path and route_path.startswith("/") else f"/{route_path}" if route_path else "/"

            ctx = UsageContext.create(
                kind="call",
                context_name=call_name,
                position="args[0]",  # Config object is first argument
                path=str(file_path),
                span=span,
                symbol_ref=handler_ref,
                metadata={
                    "route_path": normalized_path,
                    "http_method": http_method.upper() if http_method else "GET",
                    "handler_name": handler_name if handler_name != "<inline_function>" else None,
                    "receiver": receiver_name,
                    "config_based": True,  # Mark as config-object pattern
                },
            )
            contexts.append(ctx)

    return contexts


def _infer_nextjs_route(file_path: Path) -> str | None:
    """Infer Next.js route from file path.

    Converts file paths to routes:
    - pages/index.js → /
    - pages/about.js → /about
    - pages/api/users.js → /api/users
    - pages/posts/[id].js → /posts/:id
    - pages/posts/[...slug].js → /posts/*
    - app/page.tsx → /
    - app/about/page.tsx → /about
    - app/api/users/route.ts → /api/users

    Returns None if file is not a Next.js page/route.
    """
    parts = file_path.parts

    # Find pages/ or app/ directory
    page_index = None
    route_type = None
    for i, part in enumerate(parts):
        if part == "pages":
            page_index = i
            route_type = "pages"
            break
        elif part == "app":
            page_index = i
            route_type = "app"
            break

    if page_index is None:
        return None

    # Get the path parts after pages/ or app/
    route_parts = list(parts[page_index + 1:])
    if not route_parts:  # pragma: no cover
        return None

    # Get filename without extension
    filename = route_parts[-1]
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename

    # Handle App Router conventions
    if route_type == "app":
        # Only page.tsx, route.ts, etc. are valid routes
        if stem not in ("page", "route", "loading", "error", "layout"):  # pragma: no cover
            return None
        # Remove the special filename from route
        route_parts = route_parts[:-1]
    else:
        # Pages Router: replace filename stem
        route_parts[-1] = stem

    # Build the route path
    route_segments = []
    for part in route_parts:
        if part == "index":
            continue  # index.js → /
        elif part.startswith("[...") and part.endswith("]"):
            # Catch-all route: [...slug] → *
            route_segments.append("*")
        elif part.startswith("[") and part.endswith("]"):
            # Dynamic route: [id] → :id
            param = part[1:-1]
            route_segments.append(f":{param}")
        else:
            route_segments.append(part)

    route = "/" + "/".join(route_segments) if route_segments else "/"
    return route


def _extract_nextjs_usage_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Next.js file-based routing.

    Detects:
    - Files in pages/ or app/ directories
    - Default exports (page components)
    - Named exports (getServerSideProps, getStaticProps, etc.)

    Returns a list of UsageContext records for YAML pattern matching.
    """
    contexts: list[UsageContext] = []

    # Check if this file is a Next.js page
    route_path = _infer_nextjs_route(file_path)
    if not route_path:
        return contexts

    # Determine if this is an API route
    is_api_route = "/api/" in route_path or route_path.startswith("/api")

    # Check if this is an App Router route.ts file
    filename = file_path.name
    is_route_file = filename.startswith("route.")  # route.ts, route.js

    # App Router HTTP method handlers (exported from route.ts files)
    HTTP_HANDLERS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}

    # Look for exports
    for node in _nodes_of(tree.root_node, _EXPORT_STATEMENTS, nodes):

        # Check for export default
        is_default = False
        export_name = None

        for child in node.children:
            if child.type == "default":
                is_default = True
            elif child.type in ("function_declaration", "generator_function_declaration"):
                name = _find_name_in_children(child, source)
                if name:  # pragma: no branch — function_declaration always has a name
                    export_name = name
            elif child.type == "identifier":  # pragma: no cover
                export_name = _node_text(child, source)
            elif child.type == "export_clause":  # pragma: no cover
                # Named exports: export { getServerSideProps }
                for ec_child in child.children:
                    if ec_child.type == "export_specifier":
                        for spec_child in ec_child.children:
                            if spec_child.type == "identifier":
                                export_name = _node_text(spec_child, source)
                                break

        # Meaningful exports for Next.js
        meaningful_exports = {"getServerSideProps", "getStaticProps", "getStaticPaths",
                              "generateStaticParams", "generateMetadata"}

        # For route.ts files, also include HTTP method handlers
        if is_route_file:
            meaningful_exports.update(HTTP_HANDLERS)

        # Create UsageContext for meaningful exports
        if is_default or export_name in meaningful_exports:
            span = Span(
                start_line=node.start_point[0] + 1 + line_offset,
                end_line=node.end_point[0] + 1 + line_offset,
                start_col=node.start_point[1],
                end_col=node.end_point[1],
            )

            # Resolve symbol reference
            handler_ref = None
            if export_name and export_name in symbol_by_name:
                handler_ref = symbol_by_name[export_name].id

            context_name = "export.default" if is_default else f"export.{export_name}"
            concept_type = "api_route" if is_api_route else "page"

            ctx = UsageContext.create(
                kind="export",
                context_name=context_name,
                position="file",  # File-based pattern
                path=str(file_path),
                span=span,
                symbol_ref=handler_ref,
                metadata={
                    "route_path": route_path,
                    "http_method": "GET" if not is_api_route else "ANY",
                    "export_name": export_name,
                    "is_default": is_default,
                    "is_api_route": is_api_route,
                    "concept": concept_type,
                },
            )
            contexts.append(ctx)

    return contexts


def _is_index_file(file_path: Path) -> bool:
    """Check if a file is an index file (library entry point).

    Index files are the entry points for libraries, defining the public API.
    Supports various extensions used in JavaScript/TypeScript projects.
    """
    stem = file_path.stem  # filename without extension
    return stem == "index"


def _extract_library_export_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for library exports from index files.

    Libraries (as opposed to applications) expose their public API through
    exports from index files (index.ts, index.js, etc.). These exports are
    entry points for library consumers.

    Detects:
    - export default X
    - export function name() {}
    - export class Name {}
    - export const name = ...
    - export { name1, name2 }
    - export { name as alias }

    Note: Re-exports (export * from './module') are not currently detected
    as they require import resolution to determine the exported symbols.

    Returns a list of UsageContext records for YAML pattern matching.
    """
    contexts: list[UsageContext] = []

    # Only process index files
    if not _is_index_file(file_path):
        return contexts

    # Look for exports
    for node in _nodes_of(tree.root_node, _EXPORT_STATEMENTS, nodes):

        # Check for export default
        is_default = False
        export_names: list[str] = []

        for child in node.children:
            if child.type == "default":
                is_default = True
            elif child.type in ("function_declaration", "generator_function_declaration"):
                # WI-zavad: ``export function* g(){}`` is a public library export
                # like ``export function f(){}`` — surface its UsageContext too.
                name = _find_name_in_children(child, source)
                if name:
                    export_names.append(name)
            elif child.type in ("class_declaration", "abstract_class_declaration"):
                name = _find_name_in_children(child, source)
                if name:
                    export_names.append(name)
            elif child.type == "lexical_declaration":
                # export const x = ..., export let y = ...
                for decl in child.children:
                    if decl.type == "variable_declarator":
                        for dc in decl.children:
                            if dc.type == "identifier":
                                export_names.append(_node_text(dc, source))
                                break
            elif child.type == "identifier":
                # export default SomeIdentifier
                export_names.append(_node_text(child, source))
            elif child.type == "export_clause":
                # Named exports: export { name1, name2, name3 as alias }
                for ec_child in child.children:
                    if ec_child.type == "export_specifier":
                        # Get the local name (first identifier) for symbol lookup
                        # and the exported name (second identifier or alias)
                        local_name = None
                        for spec_child in ec_child.children:
                            if spec_child.type == "identifier":
                                if local_name is None:
                                    local_name = _node_text(spec_child, source)
                                # If there's an alias, we still use local name for lookup
                        if local_name:
                            export_names.append(local_name)

        # Create span for the export statement
        span = Span(
            start_line=node.start_point[0] + 1 + line_offset,
            end_line=node.end_point[0] + 1 + line_offset,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

        if is_default:
            # Default export - may or may not have a name
            export_name = export_names[0] if export_names else None
            handler_ref = None
            if export_name and export_name in symbol_by_name:
                handler_ref = symbol_by_name[export_name].id

            ctx = UsageContext.create(
                kind="library_export",
                context_name="export.default",
                position="default",
                path=str(file_path),
                span=span,
                symbol_ref=handler_ref,
                metadata={
                    "export_name": export_name,
                    "is_default": True,
                },
            )
            contexts.append(ctx)
        else:
            # Named exports - create a context for each export
            for export_name in export_names:
                handler_ref = None
                if export_name in symbol_by_name:
                    handler_ref = symbol_by_name[export_name].id

                ctx = UsageContext.create(
                    kind="library_export",
                    context_name=f"export.{export_name}",
                    position="named",
                    path=str(file_path),
                    span=span,
                    symbol_ref=handler_ref,
                    metadata={
                        "export_name": export_name,
                        "is_default": False,
                    },
                )
                contexts.append(ctx)

    return contexts


# App bootstrap function names that indicate application initialization.
# These are module-level calls (not decorators) that mount a component tree
# or initialize an application framework.
_APP_BOOTSTRAP_NAMES: frozenset[str] = frozenset({
    # React 18+
    "createRoot",
    "hydrateRoot",
    # React 17 and earlier (qualified: ReactDOM.render)
    "render",
    "hydrate",
    # React Router v6 app-level router creation
    "createBrowserRouter",
    "createHashRouter",
    "createMemoryRouter",
})

# Qualified forms where the callee is a member expression (e.g., ReactDOM.render).
# Maps receiver.method -> context_name.
_APP_BOOTSTRAP_QUALIFIED: dict[str, str] = {
    "ReactDOM.render": "ReactDOM.render",
    "ReactDOM.hydrate": "ReactDOM.hydrate",
    "ReactDOM.createRoot": "ReactDOM.createRoot",
    "ReactDOM.hydrateRoot": "ReactDOM.hydrateRoot",
    # Electron app lifecycle
    "app.whenReady": "app.whenReady",
    "app.on": "app.on",
    "app.once": "app.once",
}


def _extract_app_bootstrap_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    module_symbol: Symbol,
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for app bootstrap and lifecycle calls.

    Detects module-level calls to functions like createRoot(), ReactDOM.render(),
    hydrateRoot(), createBrowserRouter() (React SPA), and app.whenReady(),
    app.on('ready') (Electron). These initialize the application and serve
    as entry points.

    The UsageContext has symbol_ref pointing to the module symbol, so that
    framework YAML usage patterns can assign concepts (app_bootstrap, entrypoint)
    to the module, enabling entrypoint detection in entrypoints.py.

    Args:
        tree: The parsed tree-sitter tree
        source: Source file bytes
        file_path: Path to the source file
        module_symbol: The module symbol for this file
        line_offset: Line offset for Svelte/Vue script blocks

    Returns:
        List of UsageContext records for SPA bootstrap calls.
    """
    contexts: list[UsageContext] = []
    seen_names: set[str] = set()  # Deduplicate (e.g., two createRoot calls)

    for node in _nodes_of(tree.root_node, _CALL_EXPRESSIONS, nodes):

        # Get the callee node (first child of call_expression)
        callee = node.children[0] if node.children else None
        if callee is None:
            continue  # pragma: no cover

        context_name: str | None = None

        if callee.type == "identifier":
            # Bare call: createRoot(...), hydrateRoot(...)
            name = _node_text(callee, source)
            if name in _APP_BOOTSTRAP_NAMES:
                context_name = name
        elif callee.type == "member_expression":
            # Qualified call: ReactDOM.render(...), ReactDOM.createRoot(...)
            qualified = _node_text(callee, source)
            if qualified in _APP_BOOTSTRAP_QUALIFIED:
                context_name = _APP_BOOTSTRAP_QUALIFIED[qualified]
            else:
                # Check if the method name alone matches (e.g., someAlias.createRoot)
                for child in callee.children:
                    if child.type == "property_identifier":
                        method_name = _node_text(child, source)
                        if method_name in _APP_BOOTSTRAP_NAMES:
                            context_name = f"{_node_text(callee, source)}"
                        break

        if context_name is None or context_name in seen_names:
            continue

        seen_names.add(context_name)

        span = Span(
            start_line=node.start_point[0] + 1 + line_offset,
            end_line=node.end_point[0] + 1 + line_offset,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

        ctx = UsageContext.create(
            kind="call",
            context_name=context_name,
            position="caller",  # The module is the caller, not a handler
            path=str(file_path),
            span=span,
            symbol_ref=module_symbol.id,
            metadata={
                "bootstrap_function": context_name,
            },
        )
        contexts.append(ctx)

    return contexts


# HTTP / GraphQL server handler function names. These are module-level
# calls that start an HTTP listener or process an HTTP/GraphQL request.
# The framework_patterns YAML in graphql.yaml and node-http.yaml target
# these names via ``usage: kind: "^call$"`` (WI-tisam).
#
# This set covers only those two YAMLs. Other JS/TS framework YAMLs whose
# kind=call patterns are not reachable from the analyzer's UC-emission
# pipeline (adonisjs, mcp, restify, fastify.route, web_audio.*) are not fed
# by it (INV-rolul).
_HTTP_HANDLER_NAMES: frozenset[str] = frozenset({
    # Apollo Server v4 standalone HTTP listener
    "startStandaloneServer",
    # Apollo Server v3 / v4 underlying HTTP-request entrypoints
    "runHttpQuery",
    "executeHTTPGraphQLRequest",
})

# The Node modules whose ``createServer`` starts an HTTP server. A BARE
# ``createServer(...)`` (destructured-import shape: ``import { createServer }
# from 'http'``) counts only when the file imports the name from one of them:
# the name alone also calls ``net`` / ``tls`` servers (TCP, TLS) and every
# library's own factory. Read by name alone, a library's own
# ``import { createServer } from './server'`` (vite's CLI) becomes an
# ``HTTP ALL /`` route on the file, which makes TypeScript an application
# language and demotes the library's whole exported API.
_NODE_HTTP_MODULES: frozenset[str] = frozenset({"http", "https", "http2"})

# Qualified forms for Node stdlib HTTP servers. Maps ``receiver.method`` →
# context_name; the receiver may be ``http`` / ``https`` / ``http2`` (the
# Node modules) or ``Http`` (TypeScript-typed import alias).
_HTTP_HANDLER_QUALIFIED: dict[str, str] = {
    "http.createServer": "http.createServer",
    "https.createServer": "https.createServer",
    "http2.createServer": "http2.createServer",
    "Http.createServer": "Http.createServer",
}


def _extract_http_handler_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    module_symbol: Symbol,
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """Extract UsageContext records for HTTP/GraphQL server-handler calls.

    Detects module-level calls to functions like ``startStandaloneServer``
    (Apollo v4), ``runHttpQuery`` / ``executeHTTPGraphQLRequest`` (Apollo
    v3/v4), the Node stdlib ``http.createServer`` family, and a bare
    ``createServer`` (destructured-import shape) when the file imports it
    from ``http`` / ``https`` / ``http2`` (``node:`` or not; ESM or CommonJS
    destructuring). An ALIASED import (``createServer as createHttpServer``)
    is not read: reading it finds, on vite, the dev server's real HTTP
    server in ``server/ws.ts``, which makes TypeScript an application
    language and demotes the library's exported API; whether to accept
    that is undecided. Each emits a
    ``kind="call"`` UsageContext whose ``context_name`` matches the
    source-text callee form. ``graphql.yaml`` and ``node-http.yaml`` then
    route these UCs through ``match_usage_patterns`` to assign route
    concepts to the calling module (WI-tisam, INV-rolul).
    """
    contexts: list[UsageContext] = []
    seen_names: set[str] = set()  # dedupe repeated calls in one file

    # Whether a bare ``createServer`` here is Node's: imported under that
    # name from a Node HTTP module. Read only when the file mentions it.
    node_create_server = False
    if b"createServer" in source:
        named_imports, originals = _extract_named_imports(tree, source)
        node_create_server = (
            originals.get("createServer") == "createServer"
            and named_imports["createServer"].removeprefix("node:") in _NODE_HTTP_MODULES
        )

    for node in _nodes_of(tree.root_node, _CALL_EXPRESSIONS, nodes):

        callee = node.children[0] if node.children else None
        if callee is None:
            continue  # pragma: no cover

        context_name: str | None = None

        if callee.type == "identifier":
            name = _node_text(callee, source)
            if name in _HTTP_HANDLER_NAMES:
                context_name = name
            elif name == "createServer" and node_create_server:
                context_name = name
        elif callee.type == "member_expression":
            qualified = _node_text(callee, source)
            if qualified in _HTTP_HANDLER_QUALIFIED:
                context_name = _HTTP_HANDLER_QUALIFIED[qualified]

        if context_name is None or context_name in seen_names:
            continue

        seen_names.add(context_name)

        span = Span(
            start_line=node.start_point[0] + 1 + line_offset,
            end_line=node.end_point[0] + 1 + line_offset,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

        ctx = UsageContext.create(
            kind="call",
            context_name=context_name,
            position="caller",
            path=str(file_path),
            span=span,
            symbol_ref=module_symbol.id,
            metadata={
                "http_handler_function": context_name,
            },
        )
        contexts.append(ctx)

    return contexts


# Electron preload scripts (audit 0027, WI-jilik). ``contextBridge`` exists
# only in the isolated world Electron gives a preload script, so a call to
# one of these on ``contextBridge`` (or ``<x>.contextBridge``) marks its file.
_CONTEXT_BRIDGE_EXPOSURES: frozenset[str] = frozenset({
    "exposeInMainWorld", "exposeInIsolatedWorld",
})

# The ``path`` functions whose result, given ``__dirname`` and string
# segments, is a path the source spells: ``path.join`` / ``path.resolve`` and
# the destructured ``join`` / ``resolve``.
_PATH_JOINERS: frozenset[str] = frozenset({
    "path.join", "path.resolve", "join", "resolve",
})


def _js_string_value(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The text of a string literal, or of a template with no substitution."""
    if node.type == "string":
        return _node_text(node, source)[1:-1]
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.children
    ):
        return _node_text(node, source)[1:-1]
    return None


def _main_world_name(
    call: "tree_sitter.Node", method: str, source: bytes,
) -> str | None:
    """The literal name ``contextBridge.exposeInMainWorld('<name>', api)``
    hands to the page's ``window``, or None (another exposure, or a name
    the source does not spell)."""
    if method != "exposeInMainWorld":
        return None
    args = call.child_by_field_name("arguments")
    first = next((a for a in args.named_children if a.type != "comment"), None) if args else None
    return _js_string_value(first, source) if first is not None else None


def _dirname_segments(node: "tree_sitter.Node", source: bytes) -> list[str] | None:
    """The path segments after ``__dirname`` that ``node`` spells, or None.

    Decided forms: ``path.join`` / ``path.resolve`` / ``join`` / ``resolve``
    of ``__dirname`` and string literals; ``__dirname + '/<literal>'``; a
    template ``${__dirname}/<literal>``. Anything else (a variable, a call to
    another function, a substitution after ``__dirname``) is not decided.
    """
    if node.type == "call_expression":
        callee = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        if callee is None or args is None or _node_text(callee, source) not in _PATH_JOINERS:
            return None
        values = [a for a in args.named_children if a.type != "comment"]
        if not values or _node_text(values[0], source) != "__dirname":
            return None
        segments = [_js_string_value(v, source) for v in values[1:]]
        if any(seg is None for seg in segments):
            return None
        return [seg for seg in segments if seg is not None]
    if node.type == "binary_expression":
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None or _node_text(left, source) != "__dirname":
            return None
        tail = _js_string_value(right, source)
        return _concatenated_tail(tail)
    if node.type == "template_string":
        parts = [c for c in node.children if c.type not in ("`",)]
        if (not parts or parts[0].type != "template_substitution"
                or _node_text(parts[0], source) != "${__dirname}"):
            return None
        if any(c.type == "template_substitution" for c in parts[1:]):
            return None
        return _concatenated_tail("".join(_node_text(c, source) for c in parts[1:]))
    return None


def _concatenated_tail(tail: str | None) -> list[str] | None:
    """The segment a string glued onto ``__dirname`` adds: ``'/x.js'`` is
    ``x.js`` under it; text without the leading ``/`` would extend the
    directory's own name, which names no file under it."""
    if tail is None or not tail.startswith("/"):
        return None
    return [tail[1:]]


def _join_under(directory: str, segments: list[str]) -> str | None:
    """``segments`` joined onto the repo-relative ``directory``, normalised;
    None for an absolute segment or a path that leaves the repository."""
    if any(seg.startswith("/") for seg in segments):
        return None
    joined = posixpath.normpath(posixpath.join(directory or ".", *segments))
    if joined == ".." or joined.startswith("../"):
        return None
    return joined


def _extract_electron_preload_contexts(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    rel_path: str,
    module_symbol: Symbol,
    global_symbols: dict[str, Symbol],
    line_offset: int = 0,
    nodes: "_NodeIndex | None" = None,
) -> list[UsageContext]:
    """UsageContexts that name an Electron preload script (WI-jilik).

    Two facts in the source name a preload script, and each becomes a
    ``kind="call"`` UsageContext whose ``symbol_ref`` is that script's FILE
    symbol, for electron.yaml's usage rows (``api_bridge``,
    ``preload_script``) and through them the ``electron_preload`` entry:

    * a ``contextBridge.exposeInMainWorld`` / ``exposeInIsolatedWorld`` call
      anywhere in this file (receiver ``contextBridge`` or
      ``<x>.contextBridge``): ``context_name`` is
      ``contextBridge.<method>``, ``position`` ``caller``, the ref this file,
      and ``metadata.bridge_names`` every literal name the file's
      ``exposeInMainWorld`` calls hand to the page's ``window`` (the label
      gate follows ``window.<name>.`` calls of a renderer to this file);
    * a ``preload`` property of a ``webPreferences`` object whose value is a
      literal path off ``__dirname`` (:func:`_dirname_segments`), resolved
      against this file's directory, naming a file of the analysis
      (``global_symbols`` keys a file by its repo-relative path):
      ``context_name`` and ``position`` are ``webPreferences.preload``, the
      ref that file, ``metadata.preload_path`` its path.

    A path the source does not spell (a variable, a bundler constant such as
    ``MAIN_WINDOW_PRELOAD_WEBPACK_ENTRY``, ``app.getAppPath()``) or one that
    names no analysed file gives nothing: the file Electron would load is not
    decidable from the source. A path into a build output that mirrors the
    sources (electron-vite's ``../preload/index.js`` from ``src/main``) names
    no source file and gives nothing either.
    """
    contexts: list[UsageContext] = []
    seen: set[tuple[str, str]] = set()
    #: exposure -> the literal names this file hands to the page's window
    bridge_names: dict[str, set[str]] = {}
    directory = posixpath.dirname(rel_path)

    def span_of(node: "tree_sitter.Node") -> Span:
        return Span(
            start_line=node.start_point[0] + 1 + line_offset,
            end_line=node.end_point[0] + 1 + line_offset,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

    for node in _nodes_of(tree.root_node, _PRELOAD_NODES, nodes):
        if node.type == "call_expression":
            callee = node.child_by_field_name("function")
            if callee is None or callee.type != "member_expression":
                continue
            obj = callee.child_by_field_name("object")
            prop = callee.child_by_field_name("property")
            if obj is None or prop is None:
                continue  # pragma: no cover - grammar always fills both
            method = _node_text(prop, source)
            receiver = _node_text(obj, source)
            if method not in _CONTEXT_BRIDGE_EXPOSURES or not (
                receiver == "contextBridge" or receiver.endswith(".contextBridge")
            ):
                continue
            name = f"contextBridge.{method}"
            exposed = _main_world_name(node, method, source)
            if (name, module_symbol.id) in seen:
                if exposed is not None:
                    bridge_names[name].add(exposed)
                continue
            seen.add((name, module_symbol.id))
            bridge_names[name] = set() if exposed is None else {exposed}
            contexts.append(UsageContext.create(
                kind="call", context_name=name, position="caller",
                path=str(file_path), span=span_of(node),
                symbol_ref=module_symbol.id,
                metadata={"bridge_function": name},
            ))
        else:  # a pair
            key = node.child_by_field_name("key")
            value = node.child_by_field_name("value")
            if key is None or value is None:
                continue  # pragma: no cover - grammar always fills both
            if _node_text(key, source).strip("'\"") != "preload":
                continue
            holder = node.parent
            outer = holder.parent if holder is not None else None
            outer_key = outer.child_by_field_name("key") if (
                outer is not None and outer.type == "pair") else None
            if outer_key is None or _node_text(outer_key, source).strip("'\"") != "webPreferences":
                continue
            segments = _dirname_segments(value, source)
            target_path = None if segments is None else _join_under(directory, segments)
            target = global_symbols.get(target_path) if target_path else None
            if target is None or target.kind != "file":
                continue
            if ("webPreferences.preload", target.id) in seen:
                continue
            seen.add(("webPreferences.preload", target.id))
            contexts.append(UsageContext.create(
                kind="call", context_name="webPreferences.preload",
                position="webPreferences.preload",
                path=str(file_path), span=span_of(node),
                symbol_ref=target.id,
                metadata={"preload_path": target_path, "declared_in": rel_path},
            ))
    for ctx in contexts:
        names = bridge_names.get(ctx.context_name)
        if names:
            ctx.metadata["bridge_names"] = sorted(names)
    return contexts


def _resolve_base_class_js(
    base_name: str,
    child_sym: Symbol,
    candidates_by_name: dict[str, list[Symbol]],
    parsed_files: list["_ParsedFile"],
) -> Symbol | None:
    """Resolve a base class/interface name to a specific Symbol, disambiguating collisions.

    When multiple classes or interfaces share the same name (e.g., NestJS monorepo
    with multiple CatsService, or test stubs named 'Model'), uses a priority cascade:

    1. Same-file match: base class defined in the same file as the child
    2. Import-path match: child's file has ``import { Name } from './path'`` matching
       a candidate's file path (via ``_disambiguate_by_import``)
    3. First by ID: deterministic fallback (sorted by symbol ID)

    Args:
        base_name: The base class/interface name to resolve (e.g., 'Model')
        child_sym: The child class symbol (for file context)
        candidates_by_name: Multi-value lookup: name -> list of Symbol candidates
        parsed_files: All parsed files (for named_imports lookup)

    Returns:
        The resolved base class/interface Symbol, or None if no match found.
    """
    candidates = candidates_by_name.get(base_name)
    if not candidates:
        return None

    if len(candidates) == 1:
        return candidates[0]

    child_path = child_sym.path or ""

    # 1. Same-file match: prefer base defined in the same file
    same_file = [c for c in candidates if c.path == child_path]
    if len(same_file) == 1:
        return same_file[0]

    # 2. Import-path match: check if child's file imports resolve to a candidate
    # Find the parsed file for the child symbol to get its named_imports
    child_file_path = Path(child_path) if child_path else None
    if child_file_path is not None:
        for pf in parsed_files:
            if pf.path == child_file_path:
                named_imports = pf.named_imports or {}
                if base_name in named_imports:
                    import_path = named_imports[base_name]
                    # Build a symbols_by_name with just our candidates for disambiguation
                    cand_by_name: dict[str, list[Symbol]] = {base_name: candidates}
                    match = _disambiguate_by_import(
                        import_path, pf.path, base_name, cand_by_name
                    )
                    if match is not None:
                        return match
                break

    # 3. Deterministic fallback: first by symbol ID (sorted for stability)
    candidates_sorted = sorted(candidates, key=lambda c: c.id)
    return candidates_sorted[0]


def _pick_inheritance_target(
    sym: Symbol,
    class_sym: Optional[Symbol],
    iface_sym: Optional[Symbol],
) -> Optional[tuple[Symbol, str]]:
    """Choose the resolved base and its edge type for one base name.

    A CLASS source prefers a class base (``extends``) over an interface base
    (``implements``). An INTERFACE source prefers an
    interface base and falls back to a class (TypeScript lets an interface
    extend a class); either way the edge is ``extends``, because an interface
    never implements anything. A candidate that is the source itself is
    skipped. Returns ``None`` when neither candidate is usable.
    """
    if sym.kind == "interface":
        for cand in (iface_sym, class_sym):
            if cand is not None and cand.id != sym.id:
                return cand, "extends"
        return None
    if class_sym is not None and class_sym.id != sym.id:
        return class_sym, "extends"
    if iface_sym is not None and iface_sym.id != sym.id:
        return iface_sym, "implements"
    return None


def _resolved_inheritance_edge(
    sym: Symbol, target: Symbol, edge_type: str, run: AnalysisRun,
) -> Edge:
    """The resolved ``extends`` / ``implements`` edge from *sym* to *target*."""
    return Edge.create(
        src=sym.id,
        dst=target.id,
        edge_type=edge_type,
        line=sym.span.start_line if sym.span else 0,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        evidence_type=f"ast_{edge_type}",
    )


def _implements_by_class(tree: "tree_sitter.Tree", source: bytes) -> dict[str, set[str]]:
    """Each class of the file with an ``implements`` clause -> the names it
    lists, in the form the inheritance resolution uses (last segment, no type
    arguments): Pass 1's record for :func:`_extract_inheritance_edges`."""
    found: dict[str, set[str]] = {}
    for node in iter_tree(tree.root_node):
        if node.type in ("class_declaration", "abstract_class_declaration"):
            cname = _find_name_in_children(node, source)
            if not cname:  # pragma: no cover - class_declaration always names
                continue
            impls = _extract_implements_names(node, source)
            if impls:
                found.setdefault(cname, set()).update(
                    n.split("<")[0].split(".")[-1] for n in impls
                )
    return found


def _type_references(tree: "tree_sitter.Tree", source: bytes) -> list[tuple[str, list[str]]]:
    """Each top-level type alias and interface (exported or not), in file
    order, with the type names its body references: Pass 1's record for
    :func:`_extract_type_reference_edges`."""
    found: list[tuple[str, list[str]]] = []
    for node in tree.root_node.children:
        if node.type == "export_statement":
            # Unwrap: export type Foo = ...
            for child in node.children:
                if child.type in ("type_alias_declaration", "interface_declaration"):
                    node = child
                    break
        decl_name = None
        body_node = None
        if node.type == "type_alias_declaration":
            for child in node.children:
                if child.type == "type_identifier" and decl_name is None:
                    decl_name = _node_text(child, source)
                elif child.type not in ("type", "=", ";", "type_identifier",
                                         "type_parameters"):
                    # This is the type body (after the =)
                    body_node = child
        elif node.type == "interface_declaration":
            for child in node.children:
                if child.type == "type_identifier" and decl_name is None:
                    decl_name = _node_text(child, source)
                elif child.type == "interface_body":
                    body_node = child
        if decl_name and body_node:
            found.append((decl_name, _collect_type_identifiers(body_node, source)))
    return found


def _extract_inheritance_edges(
    symbols: list[Symbol],
    classes_by_name: dict[str, list[Symbol]],
    parsed_files: list["_ParsedFile"],
    run: AnalysisRun,
    package_index: _JsPackageIndex,
) -> list[Edge]:
    """Extract extends/implements edges from class and interface inheritance.

    For each class or interface with base_classes metadata, creates
    extends/implements edges to base classes/interfaces that exist in the
    analyzed codebase, and an unresolved-external edge for a base that
    resolves to none. This enables the type hierarchy linker to create
    dispatches_to edges for polymorphic dispatch. An interface source's edges
    are always ``extends`` (WI-kalug; see ``_pick_inheritance_target``).

    When multiple classes or interfaces share the same name (common in monorepos
    and repos with test stubs), uses import-aware disambiguation via
    ``_resolve_base_class_js()`` to find the correct target.

    Args:
        symbols: All extracted symbols
        classes_by_name: Multi-value lookup: class name -> list of Symbol candidates
        parsed_files: All parsed files (for named_imports lookup during disambiguation)
        run: Current analysis run for provenance

    Returns:
        List of extends/implements edges for inheritance relationships
    """
    edges: list[Edge] = []

    # Build multi-value interface lookup
    interfaces_by_name: dict[str, list[Symbol]] = {}
    for sym in symbols:
        if sym.kind == "interface":
            if sym.name not in interfaces_by_name:
                interfaces_by_name[sym.name] = []
            interfaces_by_name[sym.name].append(sym)

    # Inputs for the unresolved-external fallback:
    # (1) per-(file, class) ``implements``-clause base names — gives an unresolved
    #     external base the correct edge type (``implements`` vs ``extends``);
    # (2) per-file import maps — give the external base a real module hint
    #     (``LitElement`` -> ``lit``) and let an *aliased* import be re-resolved
    #     to its canonical name before being declared external.
    implements_by_class: dict[tuple[str, str], set[str]] = {}
    named_imports_by_path: dict[str, dict[str, str]] = {}
    namespace_imports_by_path: dict[str, dict[str, str]] = {}
    named_import_originals_by_path: dict[str, dict[str, str]] = {}
    for pf in parsed_files:
        pf_path = str(pf.path)
        named_imports_by_path[pf_path] = pf.named_imports or {}
        namespace_imports_by_path[pf_path] = pf.namespace_imports or {}
        named_import_originals_by_path[pf_path] = pf.named_import_originals or {}
        for cname, names in pf.implements_by_class.items():
            implements_by_class.setdefault((pf_path, cname), set()).update(names)

    def external_edge(sym: Symbol, base_name: str, canonical: str, raw_module: str | None) -> Edge:
        sym_path = sym.path or ""
        # An interface's bases are all ``extends`` bases (WI-kalug); the
        # implements-clause map is keyed by (path, name) and a merged
        # ``class Foo implements Bar`` must not relabel ``interface Foo
        # extends Bar``.
        is_impl = sym.kind == "class" and base_name in implements_by_class.get(
            (sym_path, sym.name), set()
        )
        edge_type = "implements" if is_impl else "extends"
        lang = sym.language
        if raw_module:
            module_hint = _normalize_import_module_hint(raw_module)
            dst_ref: ExternalRef | None = ExternalRef(
                lang=lang, module_path=module_hint, name=canonical,
            )
        else:
            module_hint = "external"
            dst_ref = None
        return Edge.create(
            src=sym.id,
            dst=f"{lang}:{module_hint}:0-0:{canonical}:unresolved",
            edge_type=edge_type,
            line=sym.span.start_line if sym.span else 0,
            confidence=0.5,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type=f"ast_{edge_type}",
            is_resolved=False,
            dst_ref=dst_ref,
        )

    for sym in symbols:
        if sym.kind not in ("class", "interface"):
            continue

        base_classes = sym.meta.get("base_classes", []) if sym.meta else []
        if not base_classes:
            continue

        sym_path = sym.path or ""
        for base_class_name in base_classes:
            # Strip generics from base class name (e.g., "Repository<User>" -> "Repository")
            de_generic = base_class_name.split("<")[0]
            # Qualified base (``React.Component``): keep the qualifier (``React``)
            # to recover its namespace-import module; resolve on the member name.
            qualifier = de_generic.split(".")[0] if "." in de_generic else None
            base_name = de_generic.split(".")[-1] if "." in de_generic else de_generic

            # A base imported from an EXTERNAL package (react, a Node core
            # module) is external even when the repo defines a class of the
            # same name; resolving by name first would bind ``import
            # {Component} from 'react'`` to the repo's own ``Component``
            # (WI-pivap).
            ni = named_imports_by_path.get(sym_path, {})
            nsi = namespace_imports_by_path.get(sym_path, {})
            raw_module = (
                ni.get(base_name)
                or nsi.get(base_name)
                or (nsi.get(qualifier) if qualifier else None)
            )
            if (
                raw_module
                and (base_name in classes_by_name or base_name in interfaces_by_name)
                and _bare_specifier_is_external(raw_module, Path(sym_path), package_index)
            ):
                canonical = named_import_originals_by_path.get(
                    sym_path, {}
                ).get(base_name, base_name)
                edges.append(external_edge(sym, base_name, canonical, raw_module))
                continue

            # Resolve against project classes and interfaces (disambiguated).
            base_sym = _resolve_base_class_js(
                base_name, sym, classes_by_name, parsed_files
            )
            iface_sym = _resolve_base_class_js(
                base_name, sym, interfaces_by_name, parsed_files
            )
            picked = _pick_inheritance_target(sym, base_sym, iface_sym)
            if picked is not None:
                edges.append(_resolved_inheritance_edge(sym, *picked, run))
            elif base_sym is None and iface_sym is None:
                # The base resolves to neither a project class nor a
                # project interface. Before declaring it external, re-resolve an
                # *aliased* import (``import { Base as B }``) on its canonical
                # name — otherwise a local class imported under an alias would be
                # mislabeled as an external base.
                canonical = named_import_originals_by_path.get(
                    sym_path, {}
                ).get(base_name, base_name)
                if canonical != base_name:
                    rb = _resolve_base_class_js(
                        canonical, sym, classes_by_name, parsed_files
                    )
                    ri = _resolve_base_class_js(
                        canonical, sym, interfaces_by_name, parsed_files
                    )
                    picked = _pick_inheritance_target(sym, rb, ri)
                    if picked is not None:
                        edges.append(_resolved_inheritance_edge(sym, *picked, run))
                        continue

                # Module hint (``raw_module``, above): named import of the
                # member, else a default/namespace import of the member, else
                # the namespace qualifier (``React`` in ``React.Component``).
                # A base imported from a RELATIVE path is intra-repo (a local
                # file whose symbol was not extracted), NOT a library — drop it
                # rather than mislabel it as external.
                if raw_module and (
                    raw_module.startswith("./") or raw_module.startswith("../")
                ):
                    continue
                edges.append(external_edge(sym, base_name, canonical, raw_module))

    return edges


# TypeScript built-in types that should not generate type-reference edges
# (``references`` edges with evidence_type ``ast_type_ref``).
_TS_BUILTIN_TYPES = frozenset({
    "string", "number", "boolean", "void", "null", "undefined",
    "never", "any", "unknown", "object", "symbol", "bigint",
    "String", "Number", "Boolean", "Object", "Symbol", "BigInt",
    "Array", "Promise", "Map", "Set", "Record", "Partial", "Readonly",
    "Pick", "Omit", "Exclude", "Extract", "Required", "NonNullable",
    "ReturnType", "Parameters", "ConstructorParameters", "InstanceType",
    "ThisType", "Awaited", "Uppercase", "Lowercase", "Capitalize",
    "Uncapitalize",
})


def _collect_type_identifiers(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Recursively collect type_identifier names from an AST subtree.

    Walks all descendants looking for type_identifier nodes (user-defined type
    references in TypeScript type expressions). Excludes built-in types like
    string, number, boolean, etc.
    """
    names: list[str] = []
    # Its own stack, in document order: a type nests as deep as it is written.
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "type_identifier":
            name = _node_text(current, source)
            if name and name not in _TS_BUILTIN_TYPES:
                names.append(name)
        stack.extend(reversed(current.children))
    return names


def _extract_type_reference_edges(
    symbols: list[Symbol],
    parsed_files: list["_ParsedFile"],
    run: "AnalysisRun",
) -> list[Edge]:
    """Extract type-reference edges from TypeScript type aliases and interfaces.

    Edges are ``references`` edges with ``evidence_type="ast_type_ref"``.
    For each type alias declaration (``type Foo = Bar & Baz``), creates such
    edges from the Foo symbol to Bar and Baz symbols. For each interface
    declaration, creates them from the interface to user-defined types
    referenced in method signatures and property types.

    This enables refactoring blast radius analysis: changing type User affects all
    type aliases and interfaces that reference it.

    Built-in types (string, number, boolean, etc.) are excluded.
    """
    edges: list[Edge] = []

    # Build lookup: (file_path, type_name) -> Symbol for resolution
    types_by_name: dict[str, list[Symbol]] = {}
    for sym in symbols:
        if sym.kind in ("type", "interface", "class", "enum"):
            if sym.name not in types_by_name:
                types_by_name[sym.name] = []
            types_by_name[sym.name].append(sym)

    # Also build symbol lookup by (path, name) for disambiguation
    symbols_by_path_name: dict[tuple[str, str], Symbol] = {}
    for sym in symbols:
        if sym.kind in ("type", "interface", "class", "enum"):
            symbols_by_path_name[(sym.path, sym.name)] = sym

    for pf in parsed_files:
        file_path_str = str(pf.path)
        for decl_name, ref_names in pf.type_references:
            # Find the source symbol
            src_sym = symbols_by_path_name.get((file_path_str, decl_name))
            if src_sym is None:  # pragma: no cover - defensive
                continue
            seen: set[str] = set()
            for ref_name in ref_names:
                if ref_name == decl_name or ref_name in seen:
                    continue
                seen.add(ref_name)

                # Resolve to target symbol — prefer same file
                candidates = types_by_name.get(ref_name, [])
                if not candidates:
                    continue
                dst_sym = (
                    symbols_by_path_name.get((file_path_str, ref_name))
                    or candidates[0]
                )
                edges.append(Edge.create(
                    src=src_sym.id,
                    dst=dst_sym.id,
                    edge_type="references",
                    line=src_sym.span.start_line if src_sym.span else 0,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_type_ref",
                ))

    return edges


def _extract_decorator_edges(
    symbols: list[Symbol],
    global_symbols: dict[str, Symbol],
    run: AnalysisRun,
) -> list[Edge]:
    """Extract decorated_by edges from decorator metadata.

    For each symbol (class, method, function) with decorators metadata,
    creates decorated_by edges to decorator functions that exist in the
    analyzed codebase. This enables visibility of decorator patterns
    like NestJS @Controller, @Injectable, @Get, etc.

    Args:
        symbols: All extracted symbols
        global_symbols: Map of name -> Symbol for decorator lookup
        run: Current analysis run for provenance

    Returns:
        List of decorated_by edges for decorator relationships
    """
    edges: list[Edge] = []

    for sym in symbols:
        if sym.meta is None:
            continue

        decorators = sym.meta.get("decorators")
        if not decorators or not isinstance(decorators, list):
            continue

        for decorator in decorators:
            if not isinstance(decorator, dict):  # pragma: no cover
                continue

            dec_name = decorator.get("name")
            if not dec_name or not isinstance(dec_name, str):  # pragma: no cover
                continue

            # Try to resolve the decorator to a symbol.
            # Only accept function-like symbols as decorator targets — a class,
            # interface, or type named "Post" is not the @Post() decorator.
            # This prevents name collision false positives (e.g., NestJS @Post()
            # resolving to a GraphQL Post data class).
            # Every kind in the set is an AXIS_LANGUAGE_CONSTRUCT kind
            # (ADR-0027): JS/TS decorators only resolve to callable
            # source-language constructs (WI-jukav).
            _DECORATOR_KINDS = {"function", "method", "arrow_function"}
            decorator_sym = global_symbols.get(dec_name)
            if decorator_sym and decorator_sym.kind not in _DECORATOR_KINDS:
                decorator_sym = None  # Wrong kind — leave as unresolved

            line = sym.span.start_line if sym.span else 0

            if decorator_sym:
                edge = Edge.create(
                    src=sym.id,
                    dst=decorator_sym.id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_decorator",
                )
                edges.append(edge)
            else:
                # Emit unresolved edge for decorators we can't resolve
                # This helps track framework decorators like @Injectable
                dst_id = f"typescript:unresolved:0-0:{dec_name}:unresolved"
                edge = Edge.create(
                    src=sym.id,
                    dst=dst_id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_decorator",
                    is_resolved=False,
                )
                edges.append(edge)

    return edges


def _detect_nestjs_decorator(
    node: "tree_sitter.Node", source: bytes
) -> tuple[str | None, str | None]:
    """Detect NestJS HTTP method decorators on a method.

    Returns (http_method, route_path) if a NestJS route decorator is found.

    Supported patterns:
    - @Get(), @Get(':id')
    - @Post(), @Post('/create')
    - @Put(), @Patch(), @Delete(), @Head(), @Options()

    Decorators appear as siblings to the method_definition in the class body.
    """
    # NestJS decorators are typically in a decorator node before the method
    # In tree-sitter, we need to look at previous siblings
    parent = node.parent
    if parent is None:  # pragma: no cover
        return None, None

    # Find the index of this node in parent's children
    idx = None
    for i, child in enumerate(parent.children):
        if child == node:
            idx = i
            break

    if idx is None or idx == 0:
        return None, None

    # Look at previous sibling(s) for decorator
    for i in range(idx - 1, -1, -1):
        sibling = parent.children[i]
        if sibling.type == "decorator":
            # Get the decorator content
            for child in sibling.children:
                # @Get() -> call_expression
                if child.type == "call_expression":
                    # Get the function name
                    for grandchild in child.children:
                        if grandchild.type == "identifier":
                            name = _node_text(grandchild, source).lower()
                            if name in HTTP_METHODS:
                                # Extract route path from first argument if present
                                route_path = None
                                for args_child in child.children:
                                    if args_child.type == "arguments":
                                        for arg in args_child.children:
                                            if arg.type == "string":
                                                route_path = _node_text(arg, source).strip("'\"")
                                                break
                                # Return uppercase HTTP method for consistency
                                return name.upper(), route_path
                # @Get without () -> just identifier (rare in NestJS)
                elif child.type == "identifier":  # pragma: no cover
                    name = _node_text(child, source).lower()
                    if name in HTTP_METHODS:
                        return name.upper(), None
        # Stop if we hit another method or non-decorator
        elif sibling.type in ("method_definition", "public_field_definition"):
            break

    return None, None


def _find_name_in_children(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Find identifier name in node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _node_text(child, source)
        if child.type == "property_identifier":
            return _node_text(child, source)
        # TypeScript uses type_identifier for class names
        if child.type == "type_identifier":
            return _node_text(child, source)
    return None


#: How many nodes' surroundings a file's ``TreeAncestors`` keeps: the passes
#: ask about a call, its callee and its argument in a row.
_JS_ANCESTORS_KEPT = 4


def _js_ancestors(root: "tree_sitter.Node") -> TreeAncestors:
    """The nodes around a node of the tree under ``root``, the nearest first,
    found by one walk down (:class:`TreeAncestors`).

    tree-sitter finds a node's ``parent`` by a walk down from the root, so a
    climb by ``parent`` costs the square of the node's depth, and one from
    each node of a nest (callbacks in callbacks, a promise chain, a minified
    bundle) the cube of its depth. Every question a pass asks of the nodes
    around a node takes them from here (``around``); a helper asked without
    them climbs."""
    return TreeAncestors(root, _JS_ANCESTORS_KEPT)


def _around(
    node: "tree_sitter.Node", around: "Sequence[tree_sitter.Node] | None",
) -> "Sequence[tree_sitter.Node]":
    """``around`` (``node``'s ancestors, the nearest first) when the caller
    has it, else the same by a climb."""
    if around is not None:
        return around
    climbed = []
    while (parent := node.parent) is not None:
        climbed.append(parent)
        node = parent
    return climbed


def _get_class_context(
    node: "tree_sitter.Node", source: bytes,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> Optional[str]:
    """Walk up the tree to find the enclosing class name.

    Returns the class name if inside a class, or None if not.
    Used to build qualified method names without recursion. ``around`` is
    ``node``'s ancestors, the nearest first (:func:`_js_ancestors`).
    """
    for current in _around(node, around):
        if current.type in ("class_declaration", "abstract_class_declaration"):
            name = _find_name_in_children(current, source)
            if name:
                return name
    return None


#: A class: a declaration, or a class expression (``ns.K = class {...}``,
#: ``module.exports = class K {...}``), which owns its ``this`` the same way.
_JS_CLASS_NODES = ("class_declaration", "abstract_class_declaration", "class")

#: A function that rebinds ``this``: an assignment inside it is not the
#: class's (an arrow function keeps the class's ``this``).
_JS_THIS_REBINDING = frozenset({
    "function_declaration", "generator_function_declaration",
    "function_expression", "function", "generator_function",
})

#: What ``_member_type_value`` says of ``null`` / ``undefined``: no type, and
#: no disagreement either (``this.x = null`` before ``this.x = new T()``).
_NO_VALUE = ""


def _enclosing_class_node(
    node: "tree_sitter.Node", around: "Sequence[tree_sitter.Node] | None" = None,
) -> "tree_sitter.Node | None":
    """The innermost class, declaration or expression, around ``node``
    (``around``: its ancestors, the nearest first)."""
    return next((a for a in _around(node, around) if a.type in _JS_CLASS_NODES), None)


def _annotation_type(annotation: "tree_sitter.Node | None", source: bytes) -> str | None:
    """The type a TypeScript annotation (``: T``) writes, as written: ``T``,
    ``ns.T``, ``T<A>``; ``T | null`` / ``T | undefined`` is ``T``. None for
    anything else (a primitive, a union of types, an object or function
    type)."""
    if annotation is None or annotation.type != "type_annotation":
        return None
    written = [c for c in annotation.named_children if c.type != "comment"]
    if len(written) != 1:  # pragma: no cover - the grammar gives one type
        return None
    typ = written[0]
    if typ.type == "union_type":
        named = [
            c for c in typ.named_children
            if _node_text(c, source) not in ("null", "undefined")
        ]
        if len(named) != 1 or len(typ.named_children) == 1:
            return None
        typ = named[0]
    if typ.type in ("type_identifier", "nested_type_identifier", "generic_type"):
        return _node_text(typ, source)
    return None


def _class_member_types(
    cls: "tree_sitter.Node", source: bytes, is_namespace: "Callable[[str], bool]",
) -> dict[str, str]:
    """What type each instance member of the class ``cls`` holds, as written:
    THE place ``this.x``'s type is decided, for every way a class gives it one.

    Declared: a field annotation (``x: T``, ``private x: T``) or a parameter
    property (``constructor(private x: T)``, ``readonly x: T``). A declared
    type is the member's type, whatever is assigned to it.
    Assigned: a field initializer (``x = new T()``) and every ``this.x =
    <value>`` in an instance method (or an arrow function inside one; a
    ``function`` rebinds ``this`` and is not read), where a value has a type
    when it is ``new T()``, ``new ns.T()`` through a namespace binding of the
    file (``is_namespace``), or a parameter of that method typed ``T``.
    Without a declaration the member has a type only when every assignment
    gives it the same one (``null`` and ``undefined`` aside); one value with
    no type, or two types, and it has none. Static members are not read: an
    instance's ``this`` does not reach them.
    """
    body = cls.child_by_field_name("body")
    declared: dict[str, set[str]] = {}
    assigned: dict[str, list[str | None]] = {}

    def value_type(value: "tree_sitter.Node", params: dict[str, str]) -> str | None:
        if value.type == "null" or (value.type == "undefined"):
            return _NO_VALUE
        if value.type == "identifier":
            return params.get(_node_text(value, source))
        if value.type != "new_expression":
            return None
        made = value.child_by_field_name("constructor")
        if made is not None and made.type == "identifier":
            return _node_text(made, source)
        head = made.child_by_field_name("object") if made is not None and made.type == "member_expression" else None
        if head is not None and head.type == "identifier" and is_namespace(_node_text(head, source)):
            return _node_text(made, source)
        return None

    def assignments(fn_body: "tree_sitter.Node", params: dict[str, str]) -> None:
        stack = [(fn_body, params)]
        while stack:
            node, in_scope = stack.pop()
            if node.type in _JS_THIS_REBINDING or node.type in _JS_CLASS_NODES:
                continue
            if node.type == "arrow_function":
                in_scope = {}
            if node.type == "assignment_expression":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                target = left.child_by_field_name("object") if left is not None and left.type == "member_expression" else None
                prop = left.child_by_field_name("property") if target is not None else None  # type: ignore[union-attr]
                if target is not None and target.type == "this" and prop is not None and right is not None:
                    assigned.setdefault(_node_text(prop, source), []).append(value_type(right, in_scope))
            stack.extend((child, in_scope) for child in node.children)

    for member in body.named_children if body is not None else ():
        if any(c.type == "static" for c in member.children):
            continue
        if member.type in ("public_field_definition", "field_definition"):
            name = member.child_by_field_name("name") or member.child_by_field_name("property")
            if name is None or name.type != "property_identifier":
                continue
            typ = _annotation_type(member.child_by_field_name("type"), source)
            if typ is not None:
                declared.setdefault(_node_text(name, source), set()).add(typ)
            value = member.child_by_field_name("value")
            if value is not None and value.type == "arrow_function":
                assignments(value, {})
            elif value is not None:
                assigned.setdefault(_node_text(name, source), []).append(value_type(value, {}))
        elif member.type == "method_definition":
            fn_body = member.child_by_field_name("body")
            params = _extract_param_types(member, source)
            if _find_name_in_children(member, source) == "constructor":
                for param in member.child_by_field_name("parameters").named_children:  # type: ignore[union-attr]
                    pattern = param.child_by_field_name("pattern")
                    typ = _annotation_type(param.child_by_field_name("type"), source)
                    if (
                        pattern is not None and pattern.type == "identifier" and typ is not None
                        and any(c.type in ("accessibility_modifier", "readonly") for c in param.children)
                    ):
                        declared.setdefault(_node_text(pattern, source), set()).add(typ)
            if fn_body is not None:
                for child in fn_body.children:
                    assignments(child, params)
    types: dict[str, str] = {}
    for member_name in set(declared) | set(assigned):
        if member_name in declared:
            if len(declared[member_name]) == 1:
                types[member_name] = next(iter(declared[member_name]))
            continue
        values = {v for v in assigned[member_name] if v != _NO_VALUE}
        if len(values) == 1 and None not in values:
            types[member_name] = str(values.pop())
    return types


def jsts_method_kind(node: "tree_sitter.Node") -> str:
    """The kind slot of a ``method_definition``: ``getter``, ``setter`` or
    ``method``, from a ``get`` / ``set`` child.

    Public because it is a production decision with two consumers: the
    analyzer's own symbol ids, and the DDG spec in ``ts_def_use``, which must
    key a method exactly as the analyzer does or the taint walk's
    ``source_fn in ddg_symbols`` lookup misses it (WI-sakir, WI-jopuf).
    """
    for child in node.children:
        if child.type == "get":
            return "getter"
        if child.type == "set":
            return "setter"
    return "method"


def _jsts_is_static(node: "tree_sitter.Node") -> bool:
    """Whether a class member (``method_definition``, ``public_field_definition``
    / ``field_definition``) is declared ``static``: a ``static`` token among its
    own children, wherever it sits beside ``async`` / ``get`` / ``readonly`` /
    an accessibility modifier."""
    return any(child.type == "static" for child in node.children)


def _jsts_member_decorators(node: "tree_sitter.Node") -> str:
    """The ``decorators`` slot of a class member's typed stable_id: ``static``
    for a static member, ``""`` for an instance member.

    A class may declare ``static error(m)`` beside ``error(m)``, ``static get
    x()`` beside ``get x()``, ``static count`` beside ``count``; each pair is
    two members with one name and one signature, which without this slot
    would tie (split only by occurrence order). The spelling is Swift's
    (``_swift_member_decorators``). ``readonly`` / ``override`` / ``async`` / an
    accessibility modifier are not hashed here."""
    return "static" if _jsts_is_static(node) else ""


def jsts_method_name(
    node: "tree_sitter.Node", source: bytes,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> Optional[str]:
    """The name slot of a ``method_definition``: ``Class.method``, prefixed by
    the NEAREST enclosing ``class_declaration`` only, or the bare name outside
    one. ``None`` when the node carries no name. Shared for the reason given on
    :func:`jsts_method_kind`. The member's own name is :func:`jsts_member_key`
    (any key form). ``around``: ``node``'s ancestors, the nearest first."""
    name = jsts_member_key(node, source)
    if name is None:
        return None
    class_name = _get_class_context(node, source, around)
    return f"{class_name}.{name}" if class_name else name


def _jsts_qualified_ancestors(
    node: "tree_sitter.Node", source: bytes,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> list[str]:
    """The enclosing classes and TypeScript ``namespace`` / ``module`` blocks
    of ``node``, outermost first: the chain its ``qualified_name`` carries.

    A ``namespace A { namespace B { class C`` is a source-level namespace, so
    ``C``'s qualified name is ``A.B.C``, not the class chain alone. Functions are not namespaces and stay out, as does an
    ambient ``declare module "m"``, whose string names a module specifier.
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type in ("class_declaration", "abstract_class_declaration"):
            return _find_name_in_children(n, source)
        if n.type in ("internal_module", "module"):
            name = n.child_by_field_name("name")
            if name is not None and name.type != "string":
                return _node_text(name, source)
        return None
    return ancestor_labels(node, label, around)


#: Type and namespace nodes whose name labels a scope a JS/TS stable_id
#: hashes (INV-fabih).
_JSTS_NAMED_SCOPES: frozenset[str] = frozenset({
    "class_declaration", "abstract_class_declaration",
})
#: Callable nodes, labelled by name and hashed signature
#: (:func:`_jsts_callable_label`).
_JSTS_CALLABLE_SCOPES: frozenset[str] = frozenset({
    "function_declaration", "generator_function_declaration", "method_definition",
})
#: The label of a class ``static {}`` block (WI-dokos): a
#: text no name can spell, so its locals leave the class's other unlabelled
#: holders (a class decorator's argument, the ``extends`` expression). A block
#: has no name and the contract forbids an ordinal, so two identical blocks
#: of one class still tie.
JSTS_STATIC_BLOCK_LABEL = "static {}"
#: Class fields: a field labels the scope of its initializer by its key, as
#: a variable does (:func:`_jsts_bound_value_label`), ``static`` in front of
#: a static field (WI-dokos).
_JSTS_FIELD_SCOPES: frozenset[str] = frozenset({
    "public_field_definition", "field_definition",
})
#: A value that is a callable: the variable or property bound to it labels
#: the scope with the callable's signature.
_JSTS_CALLABLE_VALUES: frozenset[str] = frozenset({
    "arrow_function", "function_expression", "function", "generator_function",
})


def _jsts_callable_label(name: str, callable_node: "tree_sitter.Node", source: bytes) -> str:
    """A callable's label in the scope chain (:func:`_jsts_scope`): ``name``
    and what the callable's own id hashes beside it
    (:func:`_jsts_callable_hashed`), canonically spaced (``layout_free``):
    ``r(a)``, ``m(number)void``, ``static run(x)``.

    A bare name is shared by a getter and its setter, by two redeclared
    ``function r``, by same-named consts in two sibling blocks, so labelled
    by name alone the declarations local to them would tie (WI-finam; Swift's
    analogue is WI-podor). A callable whose hashed text is ``()`` keeps
    its bare name; a name followed by ``(`` is never a bare name, so the
    spellings cannot meet. A static member's label starts with ``static``.
    A getter and its setter need no word: a setter takes one parameter, so
    its label always differs from its getter's (``p`` or ``p()number``
    against ``p(v)`` / ``p(number)``)."""
    text = layout_free(_jsts_callable_hashed(callable_node, source) or "", separators=True)
    label = name if text in ("", "()") else name + text
    if callable_node.type == "method_definition" and _jsts_is_static(callable_node):
        label = f"static {label}"
    return label


def _jsts_bound_value_label(
    name: str, value: Optional["tree_sitter.Node"], source: bytes,
) -> Optional[str]:
    """The label of a variable or property bound to ``value``: the
    callable's label when ``value`` is a callable, else ``name``."""
    if value is not None and value.type in _JSTS_CALLABLE_VALUES:
        return _jsts_callable_label(name, value, source)
    return name


def _jsts_scope(
    node: "tree_sitter.Node", source: bytes,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> list[str]:
    """The labels of every scope enclosing ``node``, outermost first: classes,
    TypeScript ``namespace`` / ``module`` blocks, named functions and methods,
    every variable a declarator binds as a single identifier, whatever its
    value, and the property key an object literal or a callable is bound to
    (INV-fabih).

    What every JS/TS stable_id hashes beside the symbol's own name. The
    emitted ``qualified_name`` carries classes and namespaces but no
    functions (:func:`_jsts_qualified_ancestors`), so two ``class Inner`` in
    functions ``a`` and ``b`` share it; hashing it alone would tie their ids,
    and deleting the first would move the second. A top-level symbol has an
    empty scope; a member of a top-level class has its class chain.

    A callable (a function or method, or the variable or property a
    function value is bound to) is labelled by :func:`_jsts_callable_label`:
    its name and the signature its own id hashes, ``static`` in front of a
    static member; one hashing ``()`` keeps its bare name. A property key
    (``a: { m() {} }``, ``a: function () {}``) labels the chain when its
    value is an object literal or a callable (a name: an identifier key; a
    string, number or computed key names none),
    so two ``m`` of two objects under two keys do not tie.

    A declarator labels a scope only when it binds one ``identifier``, as a
    variable-bound callable must to be named after it. Its ``name`` field is
    a destructuring ``object_pattern`` / ``array_pattern`` in ``const { a, b }
    = useX(cb)``, whose text is no name: hashing it would make renaming a
    binding move every id in ``cb``, and where tree-sitter-typescript's error
    recovery takes a callback's whole body for a "pattern" (``vi.mock(...,
    async original => original<typeof import('m')>())`` before a
    ``describe``), the ids of every ``it`` callback would hash that body's text.
    Such a declarator adds nothing; same-named callbacks it would have told
    apart are numbered by occurrence, as at file scope.

    A class field labels the chain by its key (:func:`jsts_member_key`),
    with its function value's signature when it holds one and ``static`` in
    front of a static field, so the callbacks of two field initializers do
    not tie; a method's key is read whatever its form (a computed, string,
    numeric or private key), so its locals do not tie with those of every
    other such method (WI-dokos). A ``static {}`` block labels the chain
    ``static {}`` (:data:`JSTS_STATIC_BLOCK_LABEL`).

    Left tied: two identical ``static {}`` blocks of one class, two
    callables of one name and one signature (``function s(a)`` declared
    twice), two members with one key, objects assigned to
    member expressions (``x.a = { m() {} }``).
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type in _JSTS_CALLABLE_SCOPES:
            member = (jsts_member_key(n, source) if n.type == "method_definition"
                      else _find_name_in_children(n, source))
            return None if member is None else _jsts_callable_label(member, n, source)
        if n.type == "class_static_block":
            return JSTS_STATIC_BLOCK_LABEL
        if n.type in _JSTS_FIELD_SCOPES:
            field = jsts_member_key(n, source)
            if field is None:
                return None
            bound = _jsts_bound_value_label(field, n.child_by_field_name("value"), source)
            return f"static {bound}" if _jsts_is_static(n) else bound
        if n.type in _JSTS_NAMED_SCOPES:
            return _find_name_in_children(n, source)
        if n.type == "pair":
            key = n.child_by_field_name("key")
            value = n.child_by_field_name("value")
            if (key is None or key.type != "property_identifier" or value is None
                    or (value.type != "object" and value.type not in _JSTS_CALLABLE_VALUES)):
                return None
            return _jsts_bound_value_label(_node_text(key, source), value, source)
        if n.type in ("internal_module", "module", "variable_declarator"):
            name = n.child_by_field_name("name")
            if name is None or (
                n.type == "variable_declarator" and name.type != "identifier"
            ):
                return None
            if n.type == "variable_declarator":
                return _jsts_bound_value_label(
                    _node_text(name, source), n.child_by_field_name("value"), source)
            return _node_text(name, source)
        return None
    return ancestor_labels(node, label, around)


def _jsts_chain(
    node: "tree_sitter.Node", source: bytes, name: str, lang: str,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> str:
    """``name`` qualified by :func:`_jsts_scope`: the qualified name a JS/TS
    callable or member hashes."""
    return _make_jsts_qualified_name(_jsts_scope(node, source, around), name, lang)


def _make_jsts_qualified_name(
    ancestors: list[str], name: str, lang: str
) -> str:
    """Build a JS/TS qualified name: ``Namespace.Class1.Class2.symbol_name``.

    JS/TS has no source-level package concept (modules are file-scoped),
    so qualified_name comprises the TypeScript namespaces and classes
    enclosing the symbol (:func:`_jsts_qualified_ancestors`) plus its
    name. The ``lang`` argument selects the separator (always ``.``
    for both javascript and typescript, but passed through the catalog
    for consistency with the other analyzers).
    """
    sep = separator_for_language(lang)  # "." for both ts and js
    parts: list[str] = list(ancestors)
    parts.append(name)
    return sep.join(parts)


#: How deep ``_ts_value_to_python`` reads arrays into lists; one nested
#: deeper is kept as its text. The value lands in a symbol's ``meta``, which
#: every later step copies and serializes, so a list as deep as the source
#: (``[[[...]]]``) would hand them the recursion this bound keeps out.
_VALUE_ARRAY_DEPTH = 32


def _ts_value_to_python(
    node: "tree_sitter.Node", source: bytes, depth: int = 0,
) -> str | int | float | bool | list | None:
    """Convert a tree-sitter AST node to a Python value representation.

    Handles strings, numbers, booleans, arrays, and identifiers.
    Returns the value or a string representation for identifiers. An array
    nested deeper than ``_VALUE_ARRAY_DEPTH`` is its text.
    """
    if node.type == "string":
        # Strip quotes from string literals
        text = _node_text(node, source)
        # Handle both single and double quotes
        if len(text) >= 2:
            if (text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'"):
                return text[1:-1]
        return text  # pragma: no cover
    elif node.type == "template_string":
        # Template string (backtick): extract content without quotes
        text = _node_text(node, source)
        if len(text) >= 2 and text[0] == '`' and text[-1] == '`':
            return text[1:-1]
        return text  # pragma: no cover
    elif node.type == "number":
        text = _node_text(node, source)
        try:
            if '.' in text:
                return float(text)
            return int(text)
        except ValueError:  # pragma: no cover
            return text
    elif node.type in ("true", "false"):
        return node.type == "true"
    elif node.type == "array" and depth < _VALUE_ARRAY_DEPTH:
        result = []
        for child in node.children:
            if child.type not in ("[", "]", ","):
                result.append(_ts_value_to_python(child, source, depth + 1))
        return result
    elif node.type == "identifier":
        # Return identifier as a string (variable reference)
        return _node_text(node, source)
    elif node.type == "member_expression":
        # Handle qualified names like AuthGuard.jwt
        return _node_text(node, source)
    # For other types, and an array nested past the bound, the text
    return _node_text(node, source)


def _extract_decorator_info(
    dec_node: "tree_sitter.Node", source: bytes
) -> dict[str, object]:
    """Extract full decorator information including arguments.

    Returns a dict with:
    - name: decorator name (e.g., "Injectable", "Controller")
    - args: list of positional arguments
    - kwargs: dict of keyword arguments (always empty for JS/TS decorators)

    TypeScript decorators don't have named kwargs like Python, so kwargs is always {}.
    """
    name = ""
    args: list[object] = []
    kwargs: dict[str, object] = {}

    # Decorator can be: @Name, @Name(), @Name(arg1, arg2)
    for child in dec_node.children:
        if child.type == "call_expression":
            # @Decorator() or @Decorator(args)
            for call_child in child.children:
                if call_child.type == "identifier":
                    name = _node_text(call_child, source)
                elif call_child.type == "member_expression":
                    name = _node_text(call_child, source)
                elif call_child.type == "arguments":
                    for arg in call_child.children:
                        if arg.type not in ("(", ")", ","):
                            args.append(_ts_value_to_python(arg, source))
        elif child.type == "identifier":  # pragma: no cover
            # @Decorator without parens (rare in TS but possible)
            name = _node_text(child, source)
        elif child.type == "member_expression":  # pragma: no cover
            # @module.Decorator without parens
            name = _node_text(child, source)

    return {"name": name, "args": args, "kwargs": kwargs}


def _extract_decorators(
    node: "tree_sitter.Node", source: bytes
) -> list[dict[str, object]]:
    """Extract all decorators for a class or method node.

    Decorators appear as sibling nodes before the decorated node,
    or as children with type 'decorator' in some grammars.

    Handles TypeScript export patterns:
    - @Decorator export class Foo {} -> decorator is sibling in export_statement
    - The decorator comes before 'export' keyword but decorates the class

    Returns list of decorator info dicts: [{"name": str, "args": list, "kwargs": dict}]
    """
    decorators: list[dict[str, object]] = []

    # Check for decorator children (some grammars nest decorators inside the declaration)
    for child in node.children:
        if child.type == "decorator":
            dec_info = _extract_decorator_info(child, source)
            if dec_info["name"]:
                decorators.append(dec_info)

    # Check siblings before this node (TypeScript pattern)
    parent = node.parent
    if parent is not None:
        idx = None
        for i, sibling in enumerate(parent.children):
            if sibling == node:
                idx = i
                break

        if idx is not None:
            # Look backward for decorator siblings
            # For export_statement: children are [decorator, export, class_declaration]
            # We need to skip 'export' keyword to find decorators
            for i in range(idx - 1, -1, -1):
                sibling = parent.children[i]
                if sibling.type == "decorator":
                    dec_info = _extract_decorator_info(sibling, source)
                    if dec_info["name"]:
                        decorators.insert(0, dec_info)  # Maintain order
                elif sibling.type in ("comment", "export"):
                    # Skip comments and 'export' keyword to find decorators
                    continue
                else:
                    # Stop at any other node (e.g., another statement)
                    break

    return decorators


def _find_field_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Return a class field's declared name — its direct ``property_identifier``
    or ``private_property_identifier`` (JS ``#x``) child — or None for a computed
    field name (``[Symbol.iterator]``), which has no stable string identity.

    Reads only the field's own name slot, NOT the decorator child (which carries
    its own identifier, e.g. ``property`` in ``@property() count``).
    """
    for child in node.children:
        if child.type in ("property_identifier", "private_property_identifier"):
            return _node_text(child, source)
    return None


def _extract_field_modifiers(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Collect a class field's modifiers: the keyword nodes ``static`` /
    ``readonly`` / ``abstract`` / ``declare`` / ``override`` plus the
    accessibility modifier (``public`` / ``private`` / ``protected``, whose value
    is the node's text). Mirrors the public-API ``modifiers`` set py.py populates
    for variables (WI-zimum)."""
    mods: list[str] = []
    for child in node.children:
        if child.type in ("static", "readonly", "abstract", "declare", "override"):
            mods.append(child.type)
        elif child.type == "accessibility_modifier":
            mods.append(_node_text(child, source))
    return mods


def _jsts_constructed_from(
    declarator: "tree_sitter.Node", source: bytes,
) -> "str | None":
    """The callee of a declarator's initializer, for ``meta['constructed_from']``.

    ``const app = new Koa()`` -> ``"Koa"``; ``const r = express.Router()`` ->
    ``"express.Router"``. Both ``new_expression`` and a plain
    ``call_expression`` count: JS frameworks use each (``new Koa()`` vs
    ``express()``), and a YAML author keying on the framework's export does
    not care which. Qualification is kept so a namespaced callee stays
    distinguishable from a same-named local.

    A computed callee (``registry[k]()``) has no static name and yields None
    rather than a guess — a pattern matching a fiction would fail silently.
    """
    value = declarator.child_by_field_name("value")
    if value is None or value.type not in ("new_expression", "call_expression"):
        return None
    callee = value.child_by_field_name(
        "constructor" if value.type == "new_expression" else "function",
    )
    if callee is None:  # pragma: no cover - the JS/TS grammar always fills
        # the callee slot: `new (f())()` and `(0,f)()` yield a
        # `parenthesized_expression` rather than nothing, and those fall
        # through to the name-shape check below. Kept as a guard against a
        # damaged parse.
        return None
    if callee.type == "identifier":
        return _node_text(callee, source)
    if callee.type == "member_expression":
        text = _node_text(callee, source)
        # Only a dotted static path qualifies; `a[b].c` is computed.
        return text if all(part.isidentifier() for part in text.split(".")) else None
    return None


def _constructed_module(
    class_name: str, ns_import_path: str | None,
) -> str | None:
    """The catalogue module a ``new`` expression's instance belongs to, or ``None``.

    ``new WebSocket(u)`` -> ``WebSocket`` (a catalogued global constructor
    keys on its own name); ``new net.Socket()`` under
    ``const net = require('net')`` -> ``net.Socket`` (the namespace import
    supplies the module and the catalogue keys the dotted form). A class the
    catalogue does not know yields ``None``: nothing is asserted for it
    (INV-misup).
    """
    if ns_import_path is not None:
        dotted = f"{_normalize_import_module_hint(ns_import_path)}.{class_name}"
        return dotted if dotted in JS_CONSTRUCTOR_TYPES else None
    return JS_CONSTRUCTOR_TYPES.get(class_name)


def _new_expression_module(
    new_node: "tree_sitter.Node",
    source: bytes,
    namespace_imports: dict[str, str] | None,
) -> str | None:
    """The catalogue module of an INLINE ``new X(...)`` receiver, or ``None``.

    The chained form (INV-misup): ``new net.Socket().write(d)`` /
    ``new XMLHttpRequest().open(..)``. Reads the constructor the same way the
    ``new_expression`` branch does (bare identifier, or ``ns.Class`` under a
    namespace import) and asks :func:`_constructed_module` -- one rule for the
    assigned and the inline shape.
    """
    ns_path: str | None = None
    class_name: str | None = None
    for child in new_node.children:
        if child.type == "identifier":
            class_name = _node_text(child, source)
            break
        if child.type == "member_expression":
            ns_name = None
            for mc in child.children:
                if mc.type == "identifier":
                    ns_name = _node_text(mc, source)
                elif mc.type == "property_identifier":
                    class_name = _node_text(mc, source)
            if ns_name and namespace_imports and ns_name in namespace_imports:
                ns_path = namespace_imports[ns_name]
            else:
                class_name = None
            break
    if class_name is None:
        return None
    return _constructed_module(class_name, ns_path)


def _extract_field_type(
    node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """Return the type-annotation text (without the leading ``: ``, e.g.
    ``"string[]"``) of a class field (``public_field_definition``) or a variable
    declarator (``const x: T``), or None when untyped (every JS binding and
    untyped TS bindings). The annotation is a direct ``type_annotation`` child in
    both shapes. ``hashed``: the text the typed stable id hashes
    (:func:`_jsts_hashed_text`)."""
    text = _jsts_hashed_text if hashed else _node_text
    for child in node.children:
        if child.type == "type_annotation":
            return text(child, source).lstrip(": ").strip() or None
    return None


def _method_signature_text(
    node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """TS-idiomatic signature of an interface ``method_signature``: ``"(): string"``.

    Built from the node's own ``formal_parameters`` plus its return
    ``type_annotation``, the same two slots the class ``method_definition`` path
    reads. Returns None when there are no parameters to read, which is the
    signal the caller uses to leave ``Symbol.signature`` unset rather than
    storing an empty string. ``hashed``: the text the typed stable id hashes
    (:func:`_jsts_hashed_text`).
    """
    params = next(
        (c for c in node.children if c.type == "formal_parameters"), None
    )
    if params is None:  # pragma: no cover - a method_signature always has them
        return None
    read = _jsts_hashed_text if hashed else _node_text
    text = read(params, source)
    ret = next((c for c in node.children if c.type == "type_annotation"), None)
    if ret is not None:
        text += ": " + read(ret, source).lstrip(": ").strip()
    return text


def _container_member_specs(
    body: "tree_sitter.Node", source: bytes
) -> list[tuple["tree_sitter.Node", str, str, Optional[str], Optional[str]]]:
    """``(node, member_name, kind, signature, hashed signature)`` per NAMED
    member of a TS ``enum_body`` / ``interface_body`` (WI-duguk); the hashed
    signature is what the typed stable id reads (:func:`_jsts_hashed_text`).

    Kinds mirror the class-member branches so a consumer sees one vocabulary:
    a callable member is a ``method``, a value member is a ``field``. Enum
    members are ``field`` for the same reason the D and Nim analyzers chose it
    — they are named values of the type.

    Members with no ``property_identifier`` are skipped and thereby left out of
    the graph: ``construct_signature`` (``new (x: number): D``) and
    ``index_signature`` (``[key: string]: unknown``) have no name to anchor, and
    inventing one would be a wrong-name phantom — strictly worse than the
    fails-safe recall miss of omitting them.
    """
    specs: list[tuple["tree_sitter.Node", str, str, Optional[str], Optional[str]]] = []
    for child in body.children:
        if child.type == "enum_assignment":
            # ``Red = 'red'`` — the name is the assignment's own identifier.
            name = _find_field_name(child, source)
            if name:
                specs.append((child, name, "field", None, None))
        elif child.type == "property_identifier":
            # A bare ``Green`` member sits directly under the enum body.
            specs.append((child, _node_text(child, source), "field", None, None))
        elif child.type == "method_signature":
            name = _find_field_name(child, source)
            if name:
                specs.append((
                    child, name, "method", _method_signature_text(child, source),
                    _method_signature_text(child, source, hashed=True),
                ))
        elif child.type == "property_signature":
            name = _find_field_name(child, source)
            if name:
                specs.append((
                    child, name, "field", _extract_field_type(child, source),
                    _extract_field_type(child, source, hashed=True),
                ))
    return specs


def _jsts_member_hashed(
    member: "tree_sitter.Node", kind: str, hashed_signature: Optional[str], source: bytes,
) -> str:
    """What an interface or enum member's typed stable id hashes beside its
    name: its type, or for a method member its signature, function-type
    names out and written through the file's imports. A method member's own
    type-parameter clause is hashed in front, by position with its bounds
    (``normalize_with_type_parameters``, as for every other TypeScript
    callable, :func:`_jsts_callable_hashed`; WI-pumut): the
    bound-only overloads ``f<T extends string>(x: T): T`` and ``f<T extends
    number>(x: T): T`` of one interface do not tie."""
    method = kind == "method"

    def normalize(text: Optional[str], type_params: Optional[list[str]]) -> str:
        hashed = canonical_type_names(
            _jsts_without_function_type_names(text or "", declaration=method, member=method),
            skip=type_params or ())
        return normalize_generic_params(hashed, type_params or [])

    if not method:
        return normalize(hashed_signature, None)
    return normalize_with_type_parameters(
        normalize, hashed_signature, member, source, clause_text=_jsts_hashed_text) or ""


def _make_container_member_symbols(
    container: "tree_sitter.Node",
    body_type: str,
    source: bytes,
    container_name: str,
    file_path: object,
    lang: str,
    run_id: str,
    line_offset: int,
    file_stable_id: str,
    ancestors: "TreeAncestors | None" = None,
) -> list["Symbol"]:
    """Symbols for an enum's / interface's named members (WI-duguk).

    Emitted from inside the container's own branch rather than as a top-level
    node-type case, so the owner name is already in hand and no span- or
    ancestor-walk is needed to find it — which is what keeps an interface and an
    implementing class in the same file from claiming each other's members.
    """
    body = next((c for c in container.children if c.type == body_type), None)
    if body is None:  # pragma: no cover - a named container always has a body
        return []
    # INV-fabih: the member hashes the container's full scope chain.
    around = ancestors(container) if ancestors is not None else None
    owner_scope = [*_jsts_scope(container, source, around), container_name]
    out: list["Symbol"] = []
    for member, member_name, kind, signature, hashed_signature in _container_member_specs(
        body, source
    ):
        span = Span(
            start_line=member.start_point[0] + 1 + line_offset,
            end_line=member.end_point[0] + 1 + line_offset,
            start_col=member.start_point[1],
            end_col=member.end_point[1],
        )
        # ``Owner.member`` — ``.`` is the JS/TS separator the containment
        # linker splits on, matching the class-member branches.
        full_name = f"{container_name}.{member_name}"
        qualified_name = _make_jsts_qualified_name(
            [*_jsts_qualified_ancestors(container, source, around), container_name],
            member_name, lang,
        )
        out.append(Symbol(
            id=_make_symbol_id(
                str(file_path), span.start_line, span.end_line,
                full_name, kind, lang,
            ),
            name=full_name,
            kind=kind,
            language=lang,
            path=str(file_path),
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            signature=signature,
            stable_id=make_typed_stable_id(
                kind,
                _jsts_member_hashed(member, kind, hashed_signature, source),
                name=member_name,
                qualified_name=_make_jsts_qualified_name(owner_scope, member_name, lang),
                file_stable_id=file_stable_id,
            ),
            qualified_name=qualified_name,
            line_span=span.end_line - span.start_line + 1,
        ))
    return out


def _is_module_level_declaration(node: "tree_sitter.Node") -> bool:
    """True when a ``lexical_declaration`` / ``variable_declaration`` sits at
    module (program) scope — directly under ``program``, or under a top-level
    ``export_statement`` (``export const X = ...``). Mirrors the Python
    analyzer's module-level-only variable contract (WI-jusus F5): function-body
    locals and block-scoped bindings are deliberately excluded to bound the
    blast radius to module constants / module state."""
    parent = node.parent
    if parent is None:  # pragma: no cover - declarations always have a parent
        return False
    if parent.type == "program":
        return True
    if parent.type == "export_statement":
        grandparent = parent.parent
        return grandparent is not None and grandparent.type == "program"
    return False


def _unwrap_paren_extends(
    paren_node: "tree_sitter.Node", source: bytes,
) -> str:
    """Extract the base class name from a parenthesized extends expression.

    TypeScript allows cast expressions in extends clauses::

        class Room extends (EventEmitter as new () => TypedEmitter<Callbacks>) {}

    The AST is: parenthesized_expression > as_expression > identifier.
    This function walks down to find the first identifier, which is the
    actual base class being extended.
    """
    for child in paren_node.children:
        if child.type in ("identifier", "type_identifier"):
            return _node_text(child, source)  # pragma: no cover — bare (Foo) not seen in practice
        if child.type == "as_expression":
            # as_expression: first child is the value being cast
            for as_child in child.children:
                if as_child.type in ("identifier", "type_identifier"):
                    return _node_text(as_child, source)
                if as_child.type == "member_expression":  # pragma: no cover
                    return _node_text(as_child, source)
    return ""  # pragma: no cover


def _extract_base_classes(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Extract base classes from a class_declaration or abstract_class_declaration node.

    Handles:
    - extends clause: class Foo extends Bar
    - implements clause: class Foo implements IBar, IBaz
    - generic types: class Foo extends Bar<T>
    - parenthesized cast: class Foo extends (Bar as new () => Baz<T>)

    Supports both TypeScript (nested extends_clause) and JavaScript (flat) grammars.

    Returns list of base class/interface names.
    """
    base_classes: list[str] = []

    for child in node.children:
        if child.type == "class_heritage":
            # class_heritage contains extends_clause and/or implements_clause
            for heritage_child in child.children:
                if heritage_child.type == "extends_clause":
                    # TypeScript: extends_clause contains the base class
                    # May have identifier/type_identifier followed by type_arguments
                    base_name = ""
                    type_args = ""
                    for extends_child in heritage_child.children:
                        if extends_child.type in ("identifier", "type_identifier"):
                            base_name = _node_text(extends_child, source)
                        elif extends_child.type == "member_expression":
                            # React.Component style
                            base_name = _node_text(extends_child, source)
                        elif extends_child.type == "generic_type":
                            # Explicit generic type like Repository<User>
                            base_name = _node_text(extends_child, source)  # pragma: no cover
                        elif extends_child.type == "parenthesized_expression":
                            # Cast expression: (EventEmitter as new () => TypedEmitter<T>)
                            # Unwrap to find the first identifier (the actual base class)
                            base_name = _unwrap_paren_extends(extends_child, source)
                        elif extends_child.type == "type_arguments":
                            # Separate type arguments like <User>
                            type_args = _node_text(extends_child, source)
                    if base_name:
                        base_classes.append(base_name + type_args)
                elif heritage_child.type == "implements_clause":
                    # implements_clause contains interface list
                    base_classes.extend(
                        _heritage_type_names(heritage_child, source)
                    )
                elif heritage_child.type == "identifier":
                    # JavaScript: class_heritage directly contains identifier
                    base_classes.append(_node_text(heritage_child, source))
                elif heritage_child.type == "member_expression":
                    # JavaScript: qualified base class like React.Component
                    base_classes.append(_node_text(heritage_child, source))

    return base_classes


def _extract_implements_names(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Return the ``implements`` clause base names of a class node.

    ``_extract_base_classes`` flattens ``extends`` and ``implements`` bases into
    one list, which is fine for the resolved path (the target Symbol's kind
    disambiguates: class -> extends, interface -> implements). The
    unresolved-external fallback has no target kind, so it needs the clause
    origin to label the edge correctly — an external ``implements OnInit``
    (Angular) must not be mislabeled ``extends``. JavaScript has no
    ``implements`` clause, so this returns ``[]`` for JS classes.
    """
    names: list[str] = []
    for child in node.children:
        if child.type == "class_heritage":
            for heritage_child in child.children:
                if heritage_child.type == "implements_clause":
                    names.extend(_heritage_type_names(heritage_child, source))
    return names


# The type nodes a heritage TYPE list (``implements A, B<T>, ns.C`` or an
# interface's ``extends A, ns.B<T>``) can name. ``nested_type_identifier`` is
# the namespace-qualified form (``ng.OnInit``); without it the reader would
# silently drop ``implements ng.OnInit``.
_HERITAGE_TYPE_NODES: frozenset[str] = frozenset({
    "identifier", "type_identifier", "generic_type", "nested_type_identifier",
})


def _heritage_type_names(
    clause: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Return the base type names a heritage type-list clause names.

    The ONE reader for a comma-separated list of TYPES — a class's
    ``implements_clause`` and an interface's ``extends_type_clause``. Names
    keep their generic arguments and namespace qualifier (``Observer<number>``,
    ``ns.Gen<string>``); the inheritance-edge extractor strips them. A class's
    ``extends`` clause is NOT a type list (it is an expression — a call, a
    cast, a member access) and has its own reader in ``_extract_base_classes``.
    """
    return [
        _node_text(c, source)
        for c in clause.children
        if c.type in _HERITAGE_TYPE_NODES
    ]


def _extract_interface_bases(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Return the bases of an ``interface_declaration`` (WI-kalug).

    ``interface Child<T> extends Base, Observer<number>`` carries an
    ``extends_type_clause``. Reading it is what gives interface symbols their
    ``base_classes`` meta; without it ``interface Child extends Base`` would
    produce no inheritance edges in the analyzer or in the core inheritance
    linker. Every base here is an ``extends`` base:
    TypeScript has no ``implements`` for an interface.
    """
    names: list[str] = []
    for child in node.children:
        if child.type == "extends_type_clause":
            names.extend(_heritage_type_names(child, source))
    return names


def _callee_last_name(
    call: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """Return the last identifier of a call_expression's callee.

    ``foo(...)`` -> ``foo``; ``a.b.forEach(...)`` -> ``forEach``. Used to name
    anonymous call-argument callbacks ``_cb_<callee>``. Returns ``None`` when
    the callee is itself an expression with no trailing name (e.g. the curried
    ``getHandler()(cb)``), in which case the caller falls back to a generic
    name.
    """
    fn = _called(call)
    if fn is None:
        # ``new X(cb)`` is a ``new_expression`` whose callee is the
        # ``constructor`` field, not ``function``.
        fn = call.child_by_field_name("constructor")
    if fn is None:  # pragma: no cover - defensive: a call/new always has a callee
        return None
    if fn.type == "identifier":
        return _node_text(fn, source)
    if fn.type == "member_expression":
        prop = fn.child_by_field_name("property")
        if prop is not None:  # pragma: no branch - member_expression always has a property
            return _node_text(prop, source)
    return None


def _classify_anon_function(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, str]]:
    """Classify an anonymous arrow / function-expression / generator node.

    Only documented callback idioms are classified (WI-zavad). Returns
    ``(category, name)``:

    * ``("call_arg", "_cb_<callee>")`` — the function is passed as an argument
      to a call (``arr.forEach(x => {})``, ``el.addEventListener('x', cb)``).
    * ``("iife", "_iife")`` — an immediately-invoked function expression
      ``(function () {})()`` / ``(() => {})()``.

    Returns ``None`` for any other position. A variable-bound, an
    object-property, an assigned or an ``export default`` function is extracted by its own
    branch, named after its binding (:func:`_bound_function_symbol`). A
    return / ternary / template-substitution function is not extracted at all
    (it has no call-site anchor for a companion incoming edge and no name, so
    extracting it would inflate dead-code false-positives).
    """
    parent = node.parent
    if parent is None:  # pragma: no cover - defensive: root is always 'program'
        return None
    # IIFE: the function sits inside a parenthesized_expression that is itself
    # the *callee* (the ``function`` field) of a call_expression. A bare
    # parenthesized function that is NOT invoked (``const x = (() => 1)``) has a
    # parenthesized_expression parent but no invoking call_expression, so it is
    # correctly skipped.
    if parent.type == "parenthesized_expression":
        grandparent = parent.parent
        if grandparent is not None and grandparent.type == "call_expression":
            callee = grandparent.child_by_field_name("function")
            if callee is not None and callee.id == parent.id:
                return ("iife", "_iife")
        return None
    # Call-argument callback: the function is a direct child of a call's
    # ``arguments`` list. Both ``foo(cb)`` (call_expression) and the canonical
    # ``new Promise((res, rej) => {})`` / ``new Observable(cb)`` constructor-
    # executor form (new_expression) qualify — the executor IS the most common
    # anonymous callback.
    if parent.type == "arguments":
        call = parent.parent
        if call is not None and call.type in ("call_expression", "new_expression"):
            callee_name = _callee_last_name(call, source)
            return (
                "call_arg",
                f"_cb_{callee_name}" if callee_name else "_cb_anonymous",
            )
    return None


#: The node types that declare a type name in a TypeScript file.
_TS_TYPE_DECLARATION_NODES = frozenset({
    "class_declaration", "abstract_class_declaration", "class", "interface_declaration",
    "type_alias_declaration", "enum_declaration", "internal_module", "module",
})


def _jsts_type_names(
    tree: "tree_sitter.Tree", source: bytes, nodes: "_NodeIndex | None" = None,
) -> FileTypeNames:
    """What the file's imports make a type name mean (WI-palus).

    A TypeScript import names a module by its specifier, so a bound name is
    written as TypeScript's own import type writes it: ``import { Foo } from
    "./foo"`` binds ``Foo`` to ``import("./foo").Foo`` (an alias, ``Foo as
    Bar``, binds ``Bar`` to the same), ``import * as ns from "./foo"`` (or a
    plain ``require``) binds ``ns`` to ``import("./foo")``, so ``ns.Foo`` is
    ``import("./foo").Foo`` too, and a default import binds its name to
    ``import("./foo").default``. Read by the call resolver's readers
    (:func:`_extract_named_imports`, :func:`_extract_namespace_imports`).
    Declared: every class, interface, type alias, enum and namespace the file
    declares, which keeps its name. No defaults: a global type (``Array``,
    ``Promise``) has no second spelling to fold.
    """
    named, originals = _extract_named_imports(tree, source, nodes)
    module_objects: set[str] = set()
    namespaces = _extract_namespace_imports(tree, source, module_objects, nodes)
    bindings = [
        (local, f'import("{module}").{originals.get(local, local)}')
        for local, module in named.items()
    ] + [
        (local, f'import("{module}")' if local in module_objects
         else f'import("{module}").default')
        for local, module in namespaces.items()
    ]
    declared = set()
    for node in _nodes_of(tree.root_node, _TS_TYPE_DECLARATION_NODES, nodes):
        name = node.child_by_field_name("name")
        if name is not None:
            declared.add(_node_text(name, source))
    return file_type_names(bindings, declared=declared)


#: The function values a variable, an object-literal key or ``export
#: default`` binds, each emitted as a ``function`` named after its binding
#: (:func:`_bound_function_symbol`).
_JSTS_BOUND_FUNCTION_VALUES: frozenset[str] = frozenset({
    "arrow_function", "function_expression", "generator_function",
})

#: The name of the symbol an anonymous ``export default`` function is: the
#: export name a default import binds (``import f from './m'`` binds ``f`` to
#: ``m``'s ``default``), never a valid declared name.
JS_DEFAULT_EXPORT_NAME = "default"


def _jsts_string_key(key: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A string key's text without its quotes (``'q-r'`` -> ``q-r``), or
    ``None`` when it is empty."""
    text = "".join(
        _node_text(c, source) for c in key.named_children if c.type == "string_fragment"
    )
    return text or None


def _jsts_pair_key_name(pair: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name an object-literal ``pair``'s key declares: an identifier key
    (``k:``) or a non-empty string key (``'q-r':``, read without quotes).
    ``None`` for a computed key (``[k]:``), whose text is an expression, and a
    numeric one (``7:``), which names no member a call spells."""
    key = pair.child_by_field_name("key")
    if key is None:  # pragma: no cover - the grammar requires a key
        return None
    if key.type == "property_identifier":
        return _node_text(key, source)
    if key.type == "string":
        return _jsts_string_key(key, source)
    return None


def _member_key(key: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """What ``o.k`` or ``o['k']`` names, or ``None`` when the key is an expression."""
    if key.type == "string":
        return _jsts_string_key(key, source)
    return _node_text(key, source) if key.type.endswith("property_identifier") else None


def _own_name(function: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name a function expression gives itself (``function send() {}``)."""
    name = function.child_by_field_name("name")
    return _node_text(name, source) if name is not None else None


def _assigned_member(assignment: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The member a function written in place is assigned to: the left side, or
    for ``module.exports = exports = function () {}`` the one next to it in the
    chain. ``None`` when the value is no such function, or goes to a name."""
    value = assignment.child_by_field_name("right")
    if value is None or value.type not in _JSTS_BOUND_FUNCTION_VALUES:
        return None
    at: "tree_sitter.Node | None" = assignment
    while at is not None and at.type == "assignment_expression":
        left = at.child_by_field_name("left")
        if left is not None and left.type in ("member_expression", "subscript_expression"):
            return left
        at = at.parent
    return None


_DOTTED = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")


def _assigned_function_name(
    assignment: "tree_sitter.Node", source: bytes, class_name: Optional[str],
) -> Optional[tuple[str, str]]:
    """The name and the kind of the function an assignment gives to a member,
    or ``None`` when it gives none (:func:`_assigned_member`) or the key is an
    expression.

    An export is a ``function`` named as an importer names it: ``exports.k`` is
    ``k``, and ``module.exports`` the function's own name, else ``default``.
    Any other member is a ``method``, since it is called on what holds it, and
    is named with that (``res.send``; ``Foo.bar`` for ``Foo.prototype.bar``;
    ``K.run`` for ``this.run`` in class ``K``). A function of that short name
    would answer a bare ``send()``, or ``lib.send()`` of an imported module.
    What holds it is left out when it is an expression (``make().run``)."""
    member = _assigned_member(assignment)
    if member is None:
        return None
    if _is_module_exports(member, source):
        value = assignment.child_by_field_name("right")
        own = _own_name(value, source) if value is not None else None
        return own or JS_DEFAULT_EXPORT_NAME, "function"
    key = member.child_by_field_name("property") or member.child_by_field_name("index")
    name = _member_key(key, source) if key is not None else None
    holder = member.child_by_field_name("object")
    if name is None or holder is None:
        return None
    held_by = _node_text(holder, source).removesuffix(".prototype")
    if held_by in ("exports", "module.exports"):
        return name, "function"
    if held_by == "this" and class_name:
        held_by = class_name
    return f"{held_by}.{name}" if _DOTTED.fullmatch(held_by) else name, "method"


#: The node types a class member's or object method's key is written as: its
#: first such child is the key (a decorator, a modifier, the parameters, a
#: type annotation and the value are other node types or come after it).
_JSTS_MEMBER_KEY_NODES: frozenset[str] = frozenset({
    "property_identifier", "private_property_identifier", "string", "number",
    "computed_property_name",
})


def jsts_member_key(member: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The key a class member (``method_definition``, ``public_field_definition``
    / ``field_definition``) or an object-literal method declares, whatever its
    form (WI-dokos): an identifier or a private
    name as written (``m``, ``#m``); a string or numeric key as its literal
    text (``'s'`` -> ``s``, ``7``); a computed key whose expression is such a
    literal as that literal (``['str']`` -> ``str``: the key ``'str'`` names
    too); any other computed key as its expression in brackets, layout-free
    (``[Symbol.iterator]``). ``None`` for an empty string key.

    Public for the reason :func:`jsts_method_kind` is: the DDG spec keys a
    method by :func:`jsts_method_name`, which reads its key here."""
    key = next((c for c in member.children if c.type in _JSTS_MEMBER_KEY_NODES), None)
    if key is None:  # pragma: no cover - the grammar requires a member's key
        return None
    if key.type == "computed_property_name":
        inner = next((c for c in key.named_children if c.type != "comment"), None)
        if inner is not None and inner.type in ("string", "number"):
            key = inner
        else:
            return f"[{layout_free(_node_text(key, source)[1:-1], separators=True)}]"
    if key.type == "string":
        return _jsts_string_key(key, source)
    return _node_text(key, source)


def _jsts_default_export_function(
    export: "tree_sitter.Node",
) -> "tree_sitter.Node | None":
    """The anonymous function an ``export default`` statement exports
    (``export default function (q) {}``, ``export default (r) => r``,
    ``export default async function* () {}``), or ``None``. A named
    ``export default function f`` is a ``declaration`` and keeps its name."""
    value = export.child_by_field_name("value")
    if (
        value is not None and value.type in _JSTS_BOUND_FUNCTION_VALUES
        and any(child.type == "default" for child in export.children)
    ):
        return value
    return None


def _bound_function_symbol(
    name: str,
    value_node: "tree_sitter.Node",
    binder: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    lang: str,
    run: AnalysisRun,
    line_offset: int,
    file_stable_id: str,
    ancestors: "TreeAncestors | None" = None,
    kind: str = "function",
) -> Symbol:
    """The ``function`` (or ``kind``) symbol of a function VALUE bound to ``name``: by a
    variable (``const f = () => 1``, ``binder`` the declaration), an
    object-literal key (``{ k: function (a) {} }``, the ``pair``), an assignment
    to a member (``exports.k = () => 1``) or ``export default`` (the
    ``export_statement``; WI-tobuf part 2).

    Positioned at the value, so the call pass finds it where the function
    is (``_get_enclosing_function``, ``_registration_handlers``). Its stable
    id hashes the scope chain enclosing ``binder``, which never holds the
    binding's own label; the doc comment is the one before ``binder``.
    ``ancestors`` gives the nodes around ``binder`` (:func:`_js_ancestors`)."""
    around = ancestors(binder) if ancestors is not None else None
    span = Span(
        start_line=value_node.start_point[0] + 1 + line_offset,
        end_line=value_node.end_point[0] + 1 + line_offset,
        start_col=value_node.start_point[1],
        end_col=value_node.end_point[1],
    )
    # Typed stable_id (spec §6 typed tier)
    norm_sig = _jsts_callable_hashed(value_node, source)
    stable_id = make_typed_stable_id(
        kind, norm_sig,
        name=name,
        qualified_name=_jsts_chain(binder, source, name, lang, around),
        file_stable_id=file_stable_id,
        is_async=declares_async(value_node),
    ) if norm_sig else None
    return Symbol(
        id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, kind, lang),
        name=name,
        kind=kind,
        language=lang,
        path=str(file_path),
        span=span,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        stable_id=stable_id,
        signature=_extract_jsts_signature(value_node, source),
        docstring=extract_preceding_doc_comment(binder, source, lang),
        shape_id=_jsts_analyzer.compute_shape_id(value_node),
        line_span=span.end_line - span.start_line + 1,
        qualified_name=_make_jsts_qualified_name(
            _jsts_qualified_ancestors(binder, source, around), name, lang,
        ),
        cyclomatic_complexity=compute_cyclomatic_complexity(value_node, lang),
    )


def _extract_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    lang: str,
    run: AnalysisRun,
    line_offset: int = 0,
    repo_root: Optional[Path] = None,
    file_lang: Optional[str] = None,
    nodes: "_NodeIndex | None" = None,
) -> list[Symbol]:
    """Extract symbols from a parsed tree (pass 1), each type a stable id
    hashes written through the file's imports (:func:`_jsts_type_names`)."""
    with resolving_type_names(_jsts_type_names(tree, source, nodes)):
        return _extract_tree_symbols(
            tree, source, file_path, lang, run, line_offset, repo_root, file_lang,
            nodes)


def _extract_tree_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    lang: str,
    run: AnalysisRun,
    line_offset: int = 0,
    repo_root: Optional[Path] = None,
    file_lang: Optional[str] = None,
    nodes: "_NodeIndex | None" = None,
) -> list[Symbol]:
    """Extract symbols from a parsed tree (pass 1).

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    Args:
        tree: Parsed tree-sitter tree
        source: Source bytes
        file_path: Path to the file
        lang: Language (javascript or typescript)
        run: Analysis run for provenance
        line_offset: Line offset for Svelte script blocks
        repo_root: Repository root for path normalisation. When provided,
            the file pseudo-node Symbol's ``name`` is the repo-relative
            path (INV-kokaj mirror of INV-vaguj). Tests calling this
            helper directly may pass ``None``.
        file_lang: Language of the FILE this tree is part of, when it differs
            from the tree's own ``lang``: a ``<script>`` block of a ``vue`` or
            ``svelte`` component (WI-rolub, WI-vavag). The file
            pseudo-node and the members' file-identity anchor take it; the
            members keep ``lang``. Defaults to ``lang``.
    """
    symbols: list[Symbol] = []
    ancestors = _js_ancestors(tree.root_node)
    if file_lang is None:
        file_lang = lang

    # Emit the file pseudo-node as kind="file" with the canonical file-id
    # shape so the orchestrator file-symbol synthesizer dedups against it
    # (existing_ids check) instead of adding a second file Symbol when edges
    # target the file id (INV-kokaj). File-kind is the cross-language
    # canonical for "this file"
    # (see analyze.base.make_file_id). The Symbol provides an enclosing
    # scope for module-level edges (route calls, bootstrap calls,
    # attribute reads on ``process``/``window``/``document``) so files
    # without explicit functions remain reachable in slice traversal.
    end_line = tree.root_node.end_point[0] + 1 + line_offset
    module_span = Span(
        start_line=1 + line_offset,
        end_line=end_line,
        start_col=0,
        end_col=0,
    )
    file_name = str(file_path)
    if repo_root is not None:
        try:
            file_name = str(file_path.relative_to(repo_root))
        except ValueError:  # pragma: no cover - defensive
            pass
    # File-identity anchor for this file's symbols (WI-bokab). ``file_name``
    # is the repo-relative path (``file_path`` is ABSOLUTE here — it comes from
    # ``find_js_ts_files(repo_root)`` etc.; the absolute-path trap), so we fold
    # the relativized form, NOT ``str(file_path)``. Folded into
    # make_typed_stable_id's containing slot so same-(kind, name, qualified_name)
    # functions/methods in different files hash distinctly. Keyed on the per-file
    # runtime ``lang`` to match the file Symbol's ``language=lang`` and the
    # orchestrator's make_file_stable_id(s.language, s.path) backstop.
    file_stable_id = make_file_stable_id(file_lang, normalize_path(file_name))
    module_symbol = Symbol(
        id=make_file_id(file_lang, str(file_path)),
        name=file_name,
        kind="file",
        language=file_lang,
        path=str(file_path),
        span=module_span,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        line_span=module_span.end_line - module_span.start_line + 1,
    )
    symbols.append(module_symbol)

    # Track nodes we've already processed as route handlers (to avoid duplicates).
    # The nodes themselves, not their ``id()``: a ``Node`` hashes and compares
    # by the syntax node it stands for, while the walk below makes a new Python
    # object for each node it visits and lets it go, so an ``id()`` names no
    # node once the object is freed and a later node can be given the same one.
    processed_handlers: set["tree_sitter.Node"] = set()
    # ``module.exports = { k: function () {} }``, ``exports.k = () => {}``:
    # the functions written in place that it exports.
    commonjs_values = _commonjs_exported_values(tree.root_node, source)
    commonjs_exported: list[Symbol] = []

    # Pre-pass: collect React.lazy(() => import('./path')) declarations.
    # Maps variable name → dynamic import path for lazy_import metadata on routes.
    lazy_import_map: dict[str, str] = {}
    for node in _nodes_of(tree.root_node, _VARIABLE_DECLARATIONS, nodes):
        _collect_react_lazy_declaration(node, source, lazy_import_map)

    for node in iter_tree(tree.root_node):
        # Skip nodes we've already processed as route handlers
        if node in processed_handlers:
            continue

        # Express-style route handler detection: app.get('/path', handler)
        # This also emits UsageContext records for YAML pattern matching.
        if node.type == "call_expression":
            http_method, route_path = _detect_route_call(node, source)
            if http_method:
                handler_node, handler_name, is_external = _find_route_handler_in_call(node, source)
                if handler_node:
                    # Mark the handler as processed to avoid extracting it again
                    processed_handlers.add(handler_node)
                    websocket = _route_options_websocket(node, source)

                    if is_external:
                        # External handler: router.post('/path', userController.createUser)
                        span = Span(
                            start_line=handler_node.start_point[0] + 1 + line_offset,
                            end_line=handler_node.end_point[0] + 1 + line_offset,
                            start_col=handler_node.start_point[1],
                            end_col=handler_node.end_point[1],
                        )
                        # The route marker's Symbol.name is "{METHOD} {path}",
                        # not the handler name. Handler identity lives in
                        # meta["handler_ref"], the key linkers/route_handler
                        # resolves against; it does not read Symbol.name
                        # (WI-zugob).
                        symbols.append(make_route_symbol(
                            language=lang,
                            path=str(file_path),
                            span=span,
                            method=http_method,
                            route_path=route_path or "",
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            handler_ref=handler_name,
                            extra_meta=dict(_WEBSOCKET_ROUTE_META) if websocket else None,
                        ))
                    else:
                        # Inline handler: router.get('/path', (req, res) => {})
                        name = None
                        if handler_node.type in (
                            "function_expression", "function", "generator_function",
                        ):
                            # named generator handler ``function* h(){}`` keeps
                            # its declared name (WI-zavad parity)
                            name = _find_name_in_children(handler_node, source)
                        if not name:
                            clean_path = route_path.replace("/", "_").replace(":", "").replace("{", "").replace("}", "") if route_path else ""
                            name = f"_{http_method}{clean_path}_handler"

                        span = Span(
                            start_line=handler_node.start_point[0] + 1 + line_offset,
                            end_line=handler_node.end_point[0] + 1 + line_offset,
                            start_col=handler_node.start_point[1],
                            end_col=handler_node.end_point[1],
                        )
                        # The inline handler IS a real function node (arrow /
                        # function / function_expression), so extract its
                        # signature like any other function symbol; otherwise
                        # route handlers would be the lone null-signature
                        # function|method nodes (INV-golap).
                        symbol = Symbol(
                            id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "function", lang),
                            name=name,
                            kind="function",
                            language=lang,
                            path=str(file_path),
                            span=span,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            stable_id=make_route_stable_id(http_method, route_path) if route_path else None,
                            meta={
                                "route_path": route_path, "http_method": http_method,
                                **(_WEBSOCKET_ROUTE_META if websocket else {}),
                            } if route_path else None,
                            signature=_extract_jsts_signature(handler_node, source),
                            line_span=span.end_line - span.start_line + 1,
                        )
                        symbols.append(symbol)
                    continue  # Skip further processing of this call_expression

        # React Router JSX route detection: <Route path="/users" element={<Users />} />
        if node.type in ("jsx_self_closing_element", "jsx_element"):
            route_path, component_name = _detect_jsx_route(node, source)
            if route_path is not None:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                # Through the shared factory, like the router-config routes
                # below: the marker is named for the ROUTE and carries the
                # component in ``handler_ref``. Named after the component, it
                # would be a second ``function`` of that name, and a call that
                # reached the name without an import would bind to the marker.
                symbols.append(make_route_symbol(
                    language=lang,
                    path=str(file_path),
                    span=span,
                    method="GET",
                    route_path=route_path,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    handler_ref=component_name,
                    extra_meta=_jsx_route_extra_meta(component_name, lazy_import_map),
                ))
                # Don't continue — let tree walk also process child nodes

        # React Router v6.4+ createBrowserRouter/createHashRouter/createMemoryRouter
        if node.type == "call_expression":
            config_routes = _detect_create_browser_router(node, source)
            for rpath, comp, extra_meta in config_routes:
                handler_name = comp or f"_route{rpath.replace('/', '_').replace(':', '').replace('*', 'splat')}_handler"
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbols.append(make_route_symbol(
                    language=lang,
                    path=str(file_path),
                    span=span,
                    method="GET",
                    route_path=rpath,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    handler_ref=comp,
                    extra_meta=dict(extra_meta),
                ))

        # Function declarations, incl. generators ``function* g() {}``
        # (``generator_function_declaration``; WI-zavad).
        # (skip if inside an export_statement - handled below)
        if node.type in ("function_declaration", "generator_function_declaration"):
            # Check if parent is export_statement - if so, skip (handled in export_statement case)
            if node.parent and node.parent.type == "export_statement":
                continue
            name = _find_name_in_children(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                signature = _extract_jsts_signature(node, source)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = _jsts_callable_hashed(node, source)
                stable_id = make_typed_stable_id(
                    "function", norm_sig,
                    name=name,
                    qualified_name=_jsts_chain(node, source, name, lang, ancestors(node)),
                    file_stable_id=file_stable_id,
                    is_async=declares_async(node),
                ) if norm_sig else None

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "function", lang),
                    name=name,
                    kind="function",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, lang),
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=_make_jsts_qualified_name(
                        _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                    ),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, lang),
                )
                symbols.append(symbol)

        # Arrow functions assigned to variables: const foo = () => {}
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for child in node.children:
                if child.type == "variable_declarator":
                    name_node = None
                    value_node = None
                    for grandchild in child.children:
                        if grandchild.type == "identifier":
                            name_node = grandchild
                        elif grandchild.type in (
                            "arrow_function", "function_expression",
                            "generator_function",
                        ):
                            # ``const f = function () {}`` (function_expression)
                            # and ``const g = function* () {}``
                            # (generator_function) take the same path as an
                            # arrow function (WI-zavad).
                            value_node = grandchild
                        elif grandchild.type == "call_expression":
                            # Pattern: const handler = catchAsync(async (req, res) => {})
                            for call_child in grandchild.children:
                                if call_child.type == "arguments":
                                    for arg in call_child.children:
                                        if arg.type in (
                                            "arrow_function",
                                            "function_expression",
                                            "generator_function",
                                        ):
                                            value_node = arg
                                            break
                                    if value_node:
                                        break
                    if name_node and value_node:
                        symbols.append(_bound_function_symbol(
                            _node_text(name_node, source), value_node, node, source,
                            file_path, lang, run, line_offset, file_stable_id, ancestors,
                        ))
                        # This arrow/function-expression is already extracted
                        # (named after its variable), so mark it processed to
                        # keep the bare anonymous-callback branch below from
                        # re-emitting it.
                        processed_handlers.add(value_node)
                    elif _is_module_level_declaration(node):
                        # A module-level value declaration (const/let/var X =
                        # ...; or a bare `let s;`) that is NOT a function emits
                        # a kind='variable' symbol so module constants / module
                        # state are visible to search, centrality, and
                        # io-boundaries (WI-jusus F5). Use the declarator's
                        # `name` FIELD (not the loop's name_node, which catches a
                        # destructuring RHS identifier): only a simple identifier
                        # name is emitted — object/array destructuring patterns
                        # emit nothing. Function-valued declarations are
                        # handled by the branch above (value_node set), so they
                        # never reach here.
                        var_name_node = child.child_by_field_name("name")
                        if var_name_node is not None and var_name_node.type == "identifier":
                            var_name = _node_text(var_name_node, source)
                            vspan = Span(
                                start_line=child.start_point[0] + 1 + line_offset,
                                end_line=child.end_point[0] + 1 + line_offset,
                                start_col=child.start_point[1],
                                end_col=child.end_point[1],
                            )
                            symbols.append(Symbol(
                                id=_make_symbol_id(str(file_path), vspan.start_line, vspan.end_line, var_name, "variable", lang),
                                name=var_name,
                                kind="variable",
                                language=lang,
                                path=str(file_path),
                                span=vspan,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                # INV-sotiv variable identity: name-scoped to the
                                # declaring file (repo-relative for location
                                # independence, WI-bokab). const/let cannot
                                # redeclare at module scope; a rare `var`
                                # redeclaration is split by the within-file
                                # collision post-pass (ADR-0035).
                                stable_id=make_variable_stable_id(lang, normalize_path(file_name), var_name),
                                signature=_extract_field_type(child, source),
                                meta=(
                                    {"constructed_from": _jsts_cf}
                                    if (_jsts_cf := _jsts_constructed_from(child, source))
                                    else None
                                ),
                                is_exported=node.parent is not None and node.parent.type == "export_statement",
                                line_span=vspan.end_line - vspan.start_line + 1,
                            ))

        # Class declarations (including abstract classes)
        elif node.type in ("class_declaration", "abstract_class_declaration"):
            name = _find_name_in_children(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )

                # Extract decorator and base class metadata
                meta: dict[str, object] | None = None
                decorators = _extract_decorators(node, source)
                base_classes = _extract_base_classes(node, source)
                if decorators or base_classes:
                    meta = {}
                    if decorators:
                        meta["decorators"] = decorators
                    if base_classes:
                        meta["base_classes"] = base_classes

                # The grammar hands us a distinct `abstract_class_declaration`,
                # so abstractness needs no inference. Recording it in
                # `modifiers` is what lets `is_abstract_type` tell a TS
                # abstract class from a concrete one, as other languages'
                # analyzers do (audit-findings 0018).
                class_modifiers = (
                    ["abstract"]
                    if node.type == "abstract_class_declaration"
                    else []
                )
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "class", lang),
                    name=name,
                    kind="class",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    # INV-fabih: the table formula over the enclosing scopes
                    # (the backstop's own value at top level).
                    stable_id=scoped_table_stable_id(
                        kind="class", lang=lang, path=file_name, name=name,
                        scope=_jsts_scope(node, source, ancestors(node)),
                    ),
                    meta=meta,
                    modifiers=class_modifiers,
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=_make_jsts_qualified_name(
                        _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                    ),
                )
                symbols.append(symbol)

        # TypeScript interface declarations
        elif node.type == "interface_declaration":
            name = _find_name_in_children(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                iface_bases = _extract_interface_bases(node, source)
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "interface", lang),
                    name=name,
                    kind="interface",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=scoped_table_stable_id(
                        kind="interface", lang=lang, path=file_name, name=name,
                        scope=_jsts_scope(node, source, ancestors(node)),
                    ),
                    meta={"base_classes": iface_bases} if iface_bases else None,
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=_make_jsts_qualified_name(
                        _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                    ),
                )
                symbols.append(symbol)
                # WI-duguk: the interface's own member signatures.
                symbols.extend(_make_container_member_symbols(
                    node, "interface_body", source, name, file_path, lang,
                    run.execution_id, line_offset, file_stable_id, ancestors,
                ))

        # TypeScript type alias declarations
        elif node.type == "type_alias_declaration":
            name = _find_name_in_children(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "type", lang),
                    name=name,
                    kind="type",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=scoped_table_stable_id(
                        kind="type", lang=lang, path=file_name, name=name,
                        scope=_jsts_scope(node, source, ancestors(node)),
                    ),
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                )
                symbols.append(symbol)

        # TypeScript enum declarations
        elif node.type == "enum_declaration":
            name = None
            for child in node.children:
                if child.type == "identifier":
                    name = _node_text(child, source)
                    break
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "enum", lang),
                    name=name,
                    kind="enum",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=scoped_table_stable_id(
                        kind="enum", lang=lang, path=file_name, name=name,
                        scope=_jsts_scope(node, source, ancestors(node)),
                    ),
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=_make_jsts_qualified_name(
                        _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                    ),
                )
                symbols.append(symbol)
                # WI-duguk: the enum's own named members.
                symbols.extend(_make_container_member_symbols(
                    node, "enum_body", source, name, file_path, lang,
                    run.execution_id, line_offset, file_stable_id, ancestors,
                ))

        # Method definitions inside classes (including getters/setters)
        elif node.type == "method_definition":
            name = jsts_member_key(node, source)
            if name:
                kind = jsts_method_kind(node)

                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                full_name = jsts_method_name(node, source, ancestors(node)) or name

                http_method, _method_route_path = _detect_nestjs_decorator(node, source)
                if http_method:
                    # Use route path if available, fall back to method name for identity
                    _nestjs_path = _method_route_path or full_name
                    stable_id = make_route_stable_id(http_method, _nestjs_path)
                else:
                    stable_id = None

                # Build meta with decorators
                # Note: Route path combination is handled by enrichment via prefix_from_parent
                # in the NestJS YAML pattern definition (see nestjs.yaml)
                meta = None
                decorators = _extract_decorators(node, source)
                if decorators:
                    meta = {"decorators": decorators}

                signature = _extract_jsts_signature(node, source)

                # Typed stable_id for non-route methods (spec §6 typed tier)
                if stable_id is None:
                    norm_sig = _jsts_callable_hashed(node, source)
                    if norm_sig:
                        stable_id = make_typed_stable_id(
                            kind, norm_sig,
                            decorators=_jsts_member_decorators(node),
                            name=name,
                            qualified_name=_jsts_chain(node, source, name, lang, ancestors(node)),
                            file_stable_id=file_stable_id,
                            is_async=declares_async(node),
                        )

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, kind, lang),
                    name=full_name,
                    kind=kind,
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=stable_id,
                    meta=meta,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, lang),
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=_make_jsts_qualified_name(
                        _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                    ),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, lang),
                )
                symbols.append(symbol)

        # Class FIELD symbols (WI-jusus). Class fields
        # parse as public_field_definition (TS) / field_definition (JS); the
        # symbol gives class state an anchor and gives field decorators (lit
        # @property/@state) something to attach a decorated_by edge to. Mirrors the method_definition branch (fields are class members
        # too): class-scoped identity via qualified_name, modifiers, and a
        # type-annotation signature. Decorators flow into _extract_decorator_edges
        # through meta["decorators"], exactly like classes/methods.
        elif node.type in ("public_field_definition", "field_definition"):
            name = _find_field_name(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                current_class_name = _get_class_context(node, source, ancestors(node))
                full_name = f"{current_class_name}.{name}" if current_class_name else name

                meta_f: dict[str, object] | None = None
                decorators = _extract_decorators(node, source)
                if decorators:
                    meta_f = {"decorators": decorators}

                field_type = _extract_field_type(node, source)
                qualified_name = _make_jsts_qualified_name(
                    _jsts_qualified_ancestors(node, source, ancestors(node)), name, lang,
                )
                # Class-scoped canonical identity: name + qualified_name +
                # file fold make same-named fields in different classes/files
                # distinct even when both are untyped (empty signature slot).
                stable_id = make_typed_stable_id(
                    "field", canonical_type_names(_jsts_without_function_type_names(
                        _extract_field_type(node, source, hashed=True) or "")),
                    decorators=_jsts_member_decorators(node),
                    name=name,
                    qualified_name=_jsts_chain(node, source, name, lang, ancestors(node)),
                    file_stable_id=file_stable_id,
                )

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, "field", lang),
                    name=full_name,
                    kind="field",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=stable_id,
                    meta=meta_f,
                    signature=field_type,
                    modifiers=_extract_field_modifiers(node, source),
                    qualified_name=qualified_name,
                    line_span=span.end_line - span.start_line + 1,
                )
                symbols.append(symbol)

        # A function value bound to an object-literal key: ``{ k: function
        # (a) {} }``, ``{ j: (b) => b }`` (WI-tobuf part 2). Named after its
        # key, as a variable-bound function is after its variable. No other
        # branch emits it: a route handler and an anonymous callback are call
        # arguments, never a key's value. ``processed_handlers`` is not
        # consulted: it holds ``id()`` of node wrappers that may be gone, and
        # a new wrapper can reuse one.
        elif node.type == "pair":
            value_node = node.child_by_field_name("value")
            key_name = _jsts_pair_key_name(node, source)
            if (
                key_name is not None and value_node is not None
                and value_node.type in _JSTS_BOUND_FUNCTION_VALUES
            ):
                symbols.append(_bound_function_symbol(
                    key_name, value_node, node, source,
                    file_path, lang, run, line_offset, file_stable_id, ancestors,
                ))
                if node.parent is not None and node.parent.id in commonjs_values:
                    commonjs_exported.append(symbols[-1])

        # A function written in place as the value of an assignment to a
        # member: ``exports.k = async () => {}``, ``res.send = function () {}``.
        elif node.type == "assignment_expression":
            value_node = node.child_by_field_name("right")
            assigned = _assigned_function_name(
                node, source, _get_class_context(node, source, ancestors(node)))
            if assigned is not None and value_node is not None:
                symbols.append(_bound_function_symbol(
                    assigned[0], value_node, node, source,
                    file_path, lang, run, line_offset, file_stable_id, ancestors, kind=assigned[1],
                ))
                if value_node.id in commonjs_values:
                    commonjs_exported.append(symbols[-1])

        # Export default function - extract the function symbol
        # (incl. ``export function* g() {}``: the direct branch above skips
        # export children, so generators must be matched here too; WI-zavad)
        elif node.type == "export_statement":
            default_value = _jsts_default_export_function(node)
            if default_value is not None:
                # ``export default function (q) {}`` / ``export default (r)
                # => r``: the function the module's ``default`` binds,
                # named ``default`` (WI-tobuf part 2).
                symbols.append(_bound_function_symbol(
                    JS_DEFAULT_EXPORT_NAME, default_value, node, source,
                    file_path, lang, run, line_offset, file_stable_id, ancestors,
                ))
            for child in node.children:
                if child.type in ("function_declaration", "generator_function_declaration"):
                    name = _find_name_in_children(child, source)
                    if name:
                        span = Span(
                            start_line=child.start_point[0] + 1 + line_offset,
                            end_line=child.end_point[0] + 1 + line_offset,
                            start_col=child.start_point[1],
                            end_col=child.end_point[1],
                        )
                        signature = _extract_jsts_signature(child, source)

                        # Typed stable_id (spec §6 typed tier)
                        norm_sig = _jsts_callable_hashed(child, source)
                        stable_id = make_typed_stable_id(
                            "function", norm_sig,
                            name=name,
                            qualified_name=_jsts_chain(child, source, name, lang, ancestors(child)),
                            file_stable_id=file_stable_id,
                            is_async=declares_async(child),
                        ) if norm_sig else None

                        symbol = Symbol(
                            id=_make_symbol_id(str(file_path), span.start_line, span.end_line, name, "function", lang),
                            name=name,
                            kind="function",
                            language=lang,
                            path=str(file_path),
                            span=span,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            stable_id=stable_id,
                            signature=signature,
                            docstring=extract_preceding_doc_comment(node, source, lang),
                            shape_id=_jsts_analyzer.compute_shape_id(child),
                            line_span=span.end_line - span.start_line + 1,
                            qualified_name=_make_jsts_qualified_name(
                                _jsts_qualified_ancestors(child, source, ancestors(child)), name, lang,
                            ),
                            cyclomatic_complexity=compute_cyclomatic_complexity(child, lang),
                        )
                        symbols.append(symbol)
                    break  # Only handle one function_declaration per export

        # Anonymous arrow / function-expression / generator callbacks passed
        # as call arguments, and IIFEs, emit function symbols so body-calls
        # attribute to them (not the file pseudo-node) and linkers anchor on a
        # real call-site symbol (WI-zavad). Route-handler
        # and variable-bound callbacks are already extracted (and added to
        # ``processed_handlers``), so the skip at the top of this loop prevents
        # double-emission. ``_classify_anon_function`` returns ``None`` for
        # return / ternary / template-substitution arrows, which emit nothing.
        elif node.type in (
            "arrow_function", "function_expression", "generator_function",
        ):
            classification = _classify_anon_function(node, source)
            if classification is not None:
                _category, anon_name = classification
                span = Span(
                    start_line=node.start_point[0] + 1 + line_offset,
                    end_line=node.end_point[0] + 1 + line_offset,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                signature = _extract_jsts_signature(node, source)
                norm_sig = _jsts_callable_hashed(node, source)
                qualified_name = _make_jsts_qualified_name(
                    _jsts_qualified_ancestors(node, source, ancestors(node)), anon_name, lang,
                )
                stable_id = make_typed_stable_id(
                    "function", norm_sig,
                    name=anon_name,
                    qualified_name=_jsts_chain(node, source, anon_name, lang, ancestors(node)),
                    file_stable_id=file_stable_id,
                    is_async=declares_async(node),
                ) if norm_sig else None
                symbols.append(Symbol(
                    id=_make_symbol_id(
                        str(file_path), span.start_line, span.end_line,
                        # The start column goes in the id's name slot as
                        # ``@<column>`` so two same-callee callbacks on ONE
                        # line (``p.then(a => a, e => e)``, two ``_iife``s) get
                        # distinct ids; Symbol.name stays the clean display
                        # name. ADR-0036 Ruling 1 allows
                        # the suffix; the validator checks it IS the column.
                        anon_name, "function", lang, column=span.start_col,
                    ),
                    name=anon_name,
                    kind="function",
                    language=lang,
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, lang),
                    shape_id=_jsts_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    qualified_name=qualified_name,
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, lang),
                    meta={"anonymous": True},
                ))
                processed_handlers.add(node)

    # Mark symbols as is_exported=True when their defining declaration sits
    # under a top-level export_statement (WI-nimug / WI-zimum).
    _mark_exported_symbols(tree.root_node, source, symbols)
    for exported in commonjs_exported:
        exported.is_exported = True
    # Two functions bound to one key on one line (``[{ canActivate: () =>
    # true }, { canActivate: () => true }]``) are two declarations with one
    # location id; the later one takes its ``@<column>`` (ADR-0036 Ruling 1).
    # Before any edge reads an id: the edge pass reads them off these symbols.
    distinguish_same_line_ids(symbols)

    return symbols


def _collect_exported_names(
    root: "tree_sitter.Node", source: bytes,
) -> set[str]:
    """Return the set of identifier names reachable via top-level exports.

    Finds names brought into the module's public API by any of these
    TypeScript / JavaScript ``export`` syntaxes under the root node
    (WI-nimug / WI-zimum):

    - ``export function foo() {}`` / ``export class Bar {}`` —
      named export of a declaration
    - ``export default function foo() {}`` /
      ``export default class Bar {}`` — default export of a named decl
    - ``export const foo = ...`` / ``export let ...`` / ``export var ...``
    - ``export { foo, bar }`` / ``export { foo as bar }`` — export_clause;
      the LOCAL name (``foo``) is collected, because the set is matched
      against declarations and ``bar`` names none (WI-sinol)
    - ``export default identifier`` where identifier is a bare name
    - TypeScript ``export = identifier``
    - CommonJS assignments, see ``_extract_commonjs_export_names``

    ``export { foo } from './bar'`` is skipped: it re-exports a binding of
    ANOTHER module and declares nothing here, so collecting ``foo`` would mark
    an unrelated same-named local declaration (WI-sinol).

    An anonymous default-exported function (``export default () => {}``)
    is the symbol named ``default`` and adds that name (WI-tobuf part 2).
    Any other default without an explicit name (``export default 42``) is
    NOT added: there is no symbol name to match.

    Only the *top-level* statements of the root module are considered.
    Nested re-exports inside a function body are rare and not part of the
    public module surface; a ``module.exports = ...`` guarded by an ``if``
    (the UMD wrapper) is therefore NOT collected.
    """
    names: set[str] = set()
    for child in root.children:
        if child.type == "export_statement":
            _extract_export_names_from_statement(child, source, names)
        elif child.type == "expression_statement":
            _extract_commonjs_export_names(child, source, names)
    return names


def _is_module_exports(node: "tree_sitter.Node", source: bytes) -> bool:
    """True iff *node* is the member expression ``module.exports``."""
    if node.type != "member_expression":
        return False
    obj = node.child_by_field_name("object")
    prop = node.child_by_field_name("property")
    return (
        obj is not None and prop is not None
        and obj.type == "identifier" and _node_text(obj, source) == "module"
        and _node_text(prop, source) == "exports"
    )


def _extract_commonjs_export_names(
    stmt: "tree_sitter.Node", source: bytes, out: set[str],
) -> None:
    """Populate *out* with the local names a CommonJS assignment exports.

    An absent name reads as a MEASURED ``is_exported=False`` (INV-kubup), so
    a CommonJS export missed here is positively claimed private (WI-tavag).
    Recognised (the shapes Node's own
    CJS named-export detection, cjs-module-lexer, recognises, minus the ones
    that bind no local declaration):

    - ``module.exports = f`` — the whole module is the binding ``f``
    - ``module.exports = { f, k: g, m() {} }`` — each property is a
      ``require()``-visible name; a shorthand or ``key: identifier`` value
      exports that local binding, and an object-literal method (which this
      analyzer emits as its own symbol) exports itself
    - ``exports.k = f`` / ``module.exports.k = f`` — one named export
    - chains, e.g. express's ``exports = module.exports = createApplication``

    A bare ``exports = f`` only rebinds the local alias and exports nothing;
    ``module.exports = require('./x')`` re-exports another module and binds no
    local declaration; a computed ``exports[k] = f`` has no static name. All
    three collect nothing. Function and class EXPRESSIONS on the right-hand
    side are not collected either: the symbol of ``exports.k = function ()
    {}`` or ``{ k: function () {} }`` is marked by its position, not by the
    name ``k``, which would mark a local ``function k`` too (:func:`_commonjs_exported_values`).
    """
    expr = stmt.child(0)
    whole = named = False
    while expr is not None and expr.type == "assignment_expression":
        left = expr.child_by_field_name("left")
        if left is not None and _is_module_exports(left, source):
            whole = True
        elif left is not None and left.type == "member_expression":
            obj = left.child_by_field_name("object")
            if obj is not None and (
                (obj.type == "identifier" and _node_text(obj, source) == "exports")
                or _is_module_exports(obj, source)
            ):
                named = True
        expr = expr.child_by_field_name("right")
    if expr is None or not (whole or named):
        return
    if expr.type == "identifier":
        out.add(_node_text(expr, source))
    elif expr.type == "object" and whole:
        for prop in expr.children:
            if prop.type == "shorthand_property_identifier":
                out.add(_node_text(prop, source))
            elif prop.type == "pair":
                value = prop.child_by_field_name("value")
                if value is not None and value.type == "identifier":
                    out.add(_node_text(value, source))
            elif prop.type == "method_definition":
                # A computed key (``[k]() {}``) has no static name.
                method_name = _find_name_in_children(prop, source)
                if method_name:
                    out.add(method_name)


def _extract_export_names_from_statement(
    node: "tree_sitter.Node", source: bytes, out: set[str],
) -> None:
    """Populate *out* with the identifier names exported by *node*."""
    reexport_from = node.child_by_field_name("source") is not None
    for child in node.children:
        ctype = child.type
        if ctype in (
            "function_declaration", "class_declaration",
            "generator_function_declaration",
            # The TypeScript declaration forms. Absent here, an ``export
            # abstract class`` / ``export interface`` / ``export enum`` /
            # ``export type`` would read as a measured "not exported"
            # (WI-sinol).
            "abstract_class_declaration", "interface_declaration",
            "enum_declaration", "type_alias_declaration",
        ):
            # ``export function* g(){}`` must mark its symbol
            # is_exported=True like ``export function f(){}`` does (WI-zavad).
            name = _find_name_in_children(child, source)
            if name:
                out.add(name)
        elif ctype == "lexical_declaration" or ctype == "variable_declaration":
            # export const foo = ... / export let ... / export var ...
            for var_child in child.children:
                if var_child.type == "variable_declarator":
                    name_node = var_child.child_by_field_name("name")
                    if name_node is not None and name_node.type == "identifier":
                        out.add(_node_text(name_node, source))
        elif ctype == "export_clause" and not reexport_from:
            # export { foo, bar } or export { foo as bar }: collect the LOCAL
            # name. The set is matched against declarations, and the alias
            # ``bar`` names no declaration -- collecting it would leave
            # ``foo`` measured "not exported" and could mark an unrelated
            # local ``bar`` (WI-sinol).
            for clause_child in child.children:
                if clause_child.type == "export_specifier":
                    name_node = clause_child.child_by_field_name("name")
                    if name_node is not None:
                        out.add(_node_text(name_node, source))
        elif ctype == "identifier":
            # ``export default foo`` — bare identifier after ``default``.
            out.add(_node_text(child, source))
    if _jsts_default_export_function(node) is not None:
        out.add(JS_DEFAULT_EXPORT_NAME)


def _mark_exported_symbols(
    root: "tree_sitter.Node",
    source: bytes,
    symbols: list[Symbol],
) -> None:
    """Decide ``Symbol.is_exported`` for every declaration in this file.

    Match by short name (split on the last dot; WI-nimug) so ``Class.method``
    style symbols created for TypeScript class members do not accidentally
    get flagged when only the class is exported — class members stay
    un-exported unless the class was the only thing exported, in which case
    they are still un-exported here (the class symbol is the public
    API entry point).

    INV-kubup: the verdict is written in BOTH directions. A module's
    ``export`` clauses are the whole of its public API, so a declaration
    absent from them is measured as not exported — including in a file with
    no exports at all, which is a measurement that nothing is exported and
    not an absence of one. The file pseudo-node is left UNDECIDED (``None``):
    the field is about individual declarations, not the per-file anchor
    (kind ``file``; INV-kokaj), so this analyzer has no rule for it and must
    not invent one.
    """
    exported_names = _collect_exported_names(root, source)
    for sym in symbols:
        if sym.kind == "file":
            continue
        short = sym.name.rsplit(".", 1)[-1] if "." in sym.name else sym.name
        sym.is_exported = short in exported_names and "." not in sym.name


_JS_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")

#: The name slot of a call through a computed property whose key no literal
#: spells (``obj[k](x)``; WI-vipos). Never a valid identifier, so it can never
#: collide with a real method name.
JS_COMPUTED_CALLEE = "<computed>"


def _literal_property_key(
    index: "tree_sitter.Node | None", source: bytes,
) -> str | None:
    """The property a computed member names, when a LITERAL spells it.

    ``ws['send']`` / ``ws["send"]`` / ``ws[`send`]`` name ``send`` exactly as
    ``ws.send`` does (WI-vipos). A key built at run time (``ws[k]``,
    ``ws['se' + k]``, a template with a substitution) names nothing, and
    neither does a literal that is not an identifier (``o['a-b']``): such a
    key cannot be a catalogue row, and a ``:`` in it would corrupt the
    colon-delimited edge id.
    """
    if index is None:  # pragma: no cover - the grammar always sets ``index``
        return None
    if index.type not in ("string", "template_string"):
        return None
    if any(c.type == "template_substitution" for c in index.named_children):
        return None
    key = _node_text(index, source)[1:-1]
    return key if _JS_IDENTIFIER_RE.match(key) else None


#: What a bare identifier is bound to, read off the scopes that enclose it
#: (WI-sofuh). ``symbol``: a declaration in this file that minted a Symbol (a
#: function, class, function-valued declarator or module-level variable).
#: ``local``: a value bound in scope that has no symbol (a parameter, a local
#: variable, a destructured name, a ``catch`` or loop binding). ``import``: an
#: ``import`` or ``require('<literal>')`` binding, which the import maps own.
_BOUND_SYMBOL = "symbol"
_BOUND_LOCAL = "local"
_BOUND_IMPORT = "import"

#: ADR-0039 ruling 6 match grade of a call this analyzer binds: every bind is
#: on evidence in hand (a declaration the call site sees in scope, a member
#: of the enclosing class), which is exact (ADR-0064).
_JS_ROUTE_SCORE_EXACT = 1.0

_JS_FUNCTION_SCOPES: frozenset[str] = frozenset({
    "function_declaration", "generator_function_declaration",
    "function_expression", "generator_function", "arrow_function",
    "method_definition",
})

#: Nodes whose direct children are statements that declare into the scope.
_JS_STATEMENT_SCOPES: frozenset[str] = frozenset({
    "program", "statement_block", "class_static_block", "switch_case",
    "switch_default",
})


def _pattern_binding_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Every name a binding PATTERN introduces (a parameter or a declarator name).

    Reads only binding positions: ``{a, b: c, d = 1}`` binds ``a``, ``c`` and
    ``d`` -- not ``b`` (a property key) and not anything in a default value.

    A pattern nests as deep as the source writes it (``{a: {b: {c}}}``), so
    the walk keeps its own stack rather than Python's: the names come out in
    the order written, and a nesting thousands deep is no ``RecursionError``.
    """
    out: list[str] = []
    stack = [node]
    while stack:
        n = stack.pop()
        t = n.type
        if t in ("identifier", "shorthand_property_identifier_pattern"):
            out.append(_node_text(n, source))
        elif t in _PATTERN_CONTAINERS:
            stack.extend(reversed(n.named_children))
        elif t in _PATTERN_FIELD:
            inner = n.child_by_field_name(_PATTERN_FIELD[t])
            if inner is not None:
                stack.append(inner)
    return out


#: Pattern nodes whose every named child is a pattern (``_pattern_binding_names``).
_PATTERN_CONTAINERS = frozenset({"object_pattern", "array_pattern", "formal_parameters", "rest_pattern"})
#: Pattern nodes with one binding field: a key's value, a default's left side,
#: a TypeScript parameter's pattern (``_pattern_binding_names``).
_PATTERN_FIELD = {
    "pair_pattern": "value",
    "assignment_pattern": "left",
    "object_assignment_pattern": "left",
    "required_parameter": "pattern",
    "optional_parameter": "pattern",
}


def _is_require_binding(declarator: "tree_sitter.Node", source: bytes) -> bool:
    """``require('<literal>')`` is the declarator's value: the import maps own it."""
    value = declarator.child_by_field_name("value")
    return (
        value is not None
        and value.type == "call_expression"
        and _require_module_string(value, source) is not None
    )


class _ScopeBinder:
    """Resolve a bare identifier by the scopes that enclose it (WI-sofuh).

    THE RULE, under every JavaScript module system: the innermost binding wins
    -- a parameter or local, then each enclosing function's declarations, then
    the file's module scope (its declarations and imports), then a global.
    The name-keyed routes (named-import disambiguation, the first
    same-package candidate, the repo-wide resolver) know none of that, and
    alone would bind ``helper(p)`` in a file that declares ``helper`` to
    another file's ``helper`` whenever one sorted first; this binder runs
    before them.

    A DECLARATION IS FOUND BY POSITION, NEVER BY NAME (INV-mozas, INV-midag).
    The walk finds the declaring NODE; the symbol is the one of that name
    whose span lies inside it (outermost first, so a function's own symbol
    beats a same-named one nested in its body). A declaration that minted no
    symbol is a value the analyzer cannot name, and is reported as ``local``.

    WHAT IT DOES NOT MODEL: ``with`` blocks, ``eval``-introduced bindings, and
    sloppy-mode block-function hoisting. ``var`` IS hoisted to the function
    (or file) it appears in. Per-scope tables are built once per scope node.
    The scopes around an identifier are read from ``ancestors``
    (:func:`_js_ancestors`), when given, not climbed.
    """

    def __init__(
        self,
        source: bytes,
        file_symbols_by_name: dict[str, list[Symbol]],
        line_offset: int,
        ancestors: "TreeAncestors | None" = None,
    ) -> None:
        self._source = source
        self._file_symbols_by_name = file_symbols_by_name
        self._line_offset = line_offset
        self._ancestors = ancestors
        self._tables: dict[int, dict[str, "tree_sitter.Node | str"]] = {}

    def bind(
        self, ref: "tree_sitter.Node", name: str,
    ) -> "tuple[str, Symbol | None] | None":
        """``(kind, symbol)`` for the binding *ref* sees, or None when unbound."""
        hit = self._find(ref, name)
        return None if hit is None else self._resolve(hit, name)

    def const_function(self, ref: "tree_sitter.Node", name: str) -> Symbol | None:
        """The function a ``const`` *name* holds, when its value names one (WI-riloj).

        ``const jf = target; jf()`` calls ``target``: a ``const`` cannot be
        rebound, so the name holds exactly what its initializer names. The
        initializer's bare identifier is bound by this same walk FROM ITS OWN
        POSITION (so a parameter it names is a value, not a same-named
        function further out), and a ``const`` naming another ``const`` is
        followed. None for a ``let`` / ``var`` (rebindable), a destructuring
        pattern, a value that is not a bare identifier, a chain that loops,
        or one that ends at anything but a function declared in this file.
        """
        seen: set[int] = set()
        hit = self._find(ref, name)
        while hit is not None and not isinstance(hit, str) and hit.id not in seen:
            seen.add(hit.id)
            name_node = hit.child_by_field_name("name")
            value = hit.child_by_field_name("value")
            declaration = hit.parent
            kind = (
                declaration.child_by_field_name("kind")
                if declaration is not None and declaration.type == "lexical_declaration"
                else None
            )
            if (
                kind is None or _node_text(kind, self._source) != "const"
                or name_node is None or name_node.type != "identifier"
                or value is None or value.type != "identifier"
            ):
                return None
            name = _node_text(value, self._source)
            hit = self._find(value, name)
            if hit is None or isinstance(hit, str):
                return None
            symbol = self._resolve(hit, name)[1]
            if symbol is not None and symbol.kind == "function":
                return symbol
        return None

    def _find(
        self, ref: "tree_sitter.Node", name: str,
    ) -> "tree_sitter.Node | str | None":
        """The declaring node *ref* sees for *name*, ``_BOUND_LOCAL`` /
        ``_BOUND_IMPORT`` for a binding with no declaring node to read, or None
        when no scope in the file binds it."""
        around = _around(ref, self._ancestors(ref) if self._ancestors is not None else None)
        for at, current in enumerate(around):
            t = current.type
            if t in _JS_FUNCTION_SCOPES:
                params = current.child_by_field_name("parameters")
                if params is None:
                    # ``x => ...``: the single parameter is a bare identifier.
                    params = current.child_by_field_name("parameter")
                if params is not None and name in _pattern_binding_names(
                    params, self._source,
                ):
                    return _BOUND_LOCAL
                if t in ("function_expression", "generator_function"):
                    # A named function expression binds its own name inside.
                    own = current.child_by_field_name("name")
                    if own is not None and _node_text(own, self._source) == name:
                        return _BOUND_LOCAL
            elif t == "catch_clause":
                param = current.child_by_field_name("parameter")
                if param is not None and name in _pattern_binding_names(
                    param, self._source,
                ):
                    return _BOUND_LOCAL
            elif t in ("for_statement", "for_in_statement"):
                if name in self._loop_names(current):
                    return _BOUND_LOCAL
            if t in _JS_STATEMENT_SCOPES:
                hit = self._table(
                    current, around[at + 1] if at + 1 < len(around) else None,
                ).get(name)
                if hit is not None:
                    return hit
        return None

    def _loop_names(self, loop: "tree_sitter.Node") -> list[str]:
        if loop.type == "for_statement":
            init = loop.child_by_field_name("initializer")
            if init is not None and init.type in (
                "lexical_declaration", "variable_declaration",
            ):
                return [
                    n for d in init.named_children
                    if d.type == "variable_declarator"
                    for n in self._declarator_names(d)
                ]
            return []
        # for (const x of xs) / for (let [k, v] in o): ``kind`` marks a
        # declaration; without it ``left`` is an assignment target, not a binding.
        if loop.child_by_field_name("kind") is None:
            return []
        left = loop.child_by_field_name("left")
        return _pattern_binding_names(left, self._source) if left is not None else []

    def _declarator_names(self, declarator: "tree_sitter.Node") -> list[str]:
        name_node = declarator.child_by_field_name("name")
        if name_node is None:  # pragma: no cover - grammar always sets it
            return []
        return _pattern_binding_names(name_node, self._source)

    def _table(
        self, scope: "tree_sitter.Node", parent: "tree_sitter.Node | None",
    ) -> dict[str, "tree_sitter.Node | str"]:
        """The bindings ``scope`` declares, ``parent`` being the node around it."""
        key = scope.id
        table = self._tables.get(key)
        if table is None:
            table = {}
            self._fill(scope, table, hoist_var=scope.type == "program" or (
                parent is not None and parent.type in _JS_FUNCTION_SCOPES
            ))
            self._tables[key] = table
        return table

    def _fill(
        self,
        scope: "tree_sitter.Node",
        table: dict[str, "tree_sitter.Node | str"],
        hoist_var: bool,
    ) -> None:
        for stmt in scope.named_children:
            self._declare(stmt, table)
        if hoist_var:
            # ``var`` anywhere in this function body (outside nested functions)
            # binds here, not in the block it is written in.
            stack = [
                c for s in scope.named_children
                if s.type not in _JS_FUNCTION_SCOPES
                for c in s.named_children
            ]
            while stack:
                n = stack.pop()
                if n.type in _JS_FUNCTION_SCOPES or n.type in (
                    "class_declaration", "class",
                ):
                    continue
                if n.type == "variable_declaration":
                    for d in n.named_children:
                        if d.type == "variable_declarator":
                            for nm in self._declarator_names(d):
                                table.setdefault(nm, d)
                stack.extend(n.named_children)

    def _declare(
        self, stmt: "tree_sitter.Node", table: dict[str, "tree_sitter.Node | str"],
    ) -> None:
        t = stmt.type
        if t == "export_statement":
            decl = stmt.child_by_field_name("declaration")
            if decl is not None:
                self._declare(decl, table)
            return
        if t in (
            "function_declaration", "generator_function_declaration",
            "class_declaration", "abstract_class_declaration",
            "enum_declaration",
        ):
            name_node = stmt.child_by_field_name("name")
            if name_node is not None:
                table.setdefault(_node_text(name_node, self._source), stmt)
        elif t in ("lexical_declaration", "variable_declaration"):
            for d in stmt.named_children:
                if d.type != "variable_declarator":
                    continue
                bound: "tree_sitter.Node | str" = (
                    _BOUND_IMPORT if _is_require_binding(d, self._source) else d
                )
                for nm in self._declarator_names(d):
                    table.setdefault(nm, bound)
        elif t == "import_statement":
            for n in iter_tree(stmt):
                if n.type == "identifier" and n.parent is not None and n.parent.type in (
                    "import_clause", "namespace_import", "import_specifier",
                    "import_require_clause",
                ):
                    # ``import {a as b}``: only the LAST identifier is bound.
                    if n.parent.type == "import_specifier" and n.next_named_sibling is not None:
                        continue
                    table.setdefault(_node_text(n, self._source), _BOUND_IMPORT)

    def _resolve(
        self, hit: "tree_sitter.Node | str", name: str,
    ) -> "tuple[str, Symbol | None]":
        if isinstance(hit, str):
            return hit, None
        start = (hit.start_point[0] + 1 + self._line_offset, hit.start_point[1])
        end = (hit.end_point[0] + 1 + self._line_offset, hit.end_point[1])
        inside = [
            ((s.span.start_line, s.span.start_col), i, s)
            for i, s in enumerate(self._file_symbols_by_name.get(name, ()))
            if s.span is not None
            and start <= (s.span.start_line, s.span.start_col)
            and (s.span.end_line, s.span.end_col) <= end
        ]
        if not inside:
            return _BOUND_LOCAL, None
        # Outermost first: a function's own symbol beats a same-named one
        # declared inside its body.
        return _BOUND_SYMBOL, min(inside)[2]


#: Event listeners whose catalogue row matches the method NAME while only
#: some EVENTS carry data from outside the process (WI-punar). Keyed by the dst's
#: (module, name); each value is ``(events, carries)``: when ``carries`` the set
#: lists the events that DO receive outside data (every other literal crosses
#: nothing), otherwise it lists the ones that do NOT (custom events still do).
#:
#: ``process.on``: only ``message`` is the IPC channel from a parent;
#: ``exit``, ``uncaughtException``, the signals and the rest hand the handler
#: an in-process value. ``WebSocket``: the
#: catalogue note already rules that ``open`` and ``error`` carry nothing and
#: ``message`` / ``close`` do; ``EventSource`` likewise for ``open`` / ``error``,
#: with custom named events still carrying data.
#:
#: The third element is the target kind a CROSSING site is stamped with.
#: Every site of a listed listener is stamped, crossing or not; a crossing
#: site's stamp names its kind. A non-literal event is stamped ``unresolved``.
_LISTENER_EVENTS: dict[tuple[str, str], tuple[frozenset[str], bool, str]] = {
    ("process", "on"): (frozenset({"message"}), True, "pipe"),
    ("WebSocket", "addEventListener"): (frozenset({"message", "close"}), True, "net_stream"),
    ("EventSource", "addEventListener"): (frozenset({"open", "error"}), False, "net_stream"),
}


def _stamp_listener_event_crossing(
    edges: list[Edge], first_new: int, call_node: "tree_sitter.Node", source: bytes,
) -> None:
    """Stamp ``io_target_kind: in_memory`` on a listener whose event crosses nothing.

    ``process.on("uncaughtException", h)`` matches the ``ipc_recv`` row
    written for ``process.on("message", h)``, and every ``ipc_recv`` mints
    ``untrusted_input``. The row sees the callee; the event is the FIRST
    ARGUMENT, so only the call site can say (WI-punar). A crossing event is
    stamped with the crossing kind ``_LISTENER_EVENTS`` gives it; for one
    that crosses nothing, ``in_memory`` is the existing
    vocabulary for "this site crosses nothing" (WI-lipis): the tagger skips
    the chain while the call still counts as examined, and taint mints no
    source there, so no consumer needs a new field. A non-literal event is
    stamped ``unresolved``, which every consumer reads as "no opinion".
    """
    args = call_node.child_by_field_name("arguments")
    named = [c for c in args.children if c.is_named] if args is not None else []
    fragment = (
        next((c for c in named[0].children if c.type == "string_fragment"), None)
        if named and named[0].type == "string" else None
    )
    event = _node_text(fragment, source) if fragment is not None else None
    for edge in edges[first_new:]:
        parts = edge.dst.split(":")
        rule = _LISTENER_EVENTS.get((parts[1], parts[-2])) if len(parts) >= 5 else None
        if rule is None:
            continue
        events, carries, crossing_kind = rule
        if event is None:
            kind = "unresolved"
        elif (event in events) is carries:
            kind = crossing_kind
        else:
            kind = "in_memory"
        if edge.meta is None:
            edge.meta = {}
        write_meta_key(edge.meta, "io_target_kind", kind)


def _called(call: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """What a call expression calls (``called_expression``)."""
    return called_expression(call, ("function",), _MISPLACED_OPERATORS)


def _callee_name_token(func_node: "tree_sitter.Node | None") -> "tree_sitter.Node | None":
    """The token that NAMES the callee of a call whose function part is ``func_node``.

    The identifier of a bare call (``helper(x)``), the property of a member
    call (``load`` in ``store.load(k)``, the second ``foo`` in
    ``this.foo.foo()``). A computed member (``obj['m']()``) writes no name
    token, and neither does any other callee form: ``None``.
    """
    if func_node is None:
        return None
    if func_node.type == "identifier":
        return func_node
    if func_node.type == "member_expression":
        return func_node.child_by_field_name("property")
    return None


def _construction_argument_count(node: "tree_sitter.Node") -> int | None:
    """How many arguments a ``new`` expression writes, or ``None`` when the
    source does not say: ``new Date()`` and ``new Date`` are 0, ``new
    Date(a, b)`` is 2, and a spread (``new Date(...parts)``) is as many as
    the value holds at run time."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return 0
    written = [child for child in arguments.named_children if child.type != "comment"]
    if any(child.type == "spread_element" for child in written):
        return None
    return len(written)


def _constructed_name_token(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The token that NAMES what a ``new`` expression constructs: the
    identifier of ``new Map()``, the property of ``new ns.Client()``; ``None``
    for any other form (``new (pick())()``, ``new table[k]()``)."""
    for child in node.children:
        if child.type == "identifier":
            return child
        if child.type == "member_expression":
            return child.child_by_field_name("property")
    return None


def _stamp_callee_token(
    edges: list[Edge], first_new: int, func_node: "tree_sitter.Node | None",
    source: bytes, line_offset: int,
) -> None:
    """Stamp ``callee_token`` on the ``calls`` edges one call site produced.

    Only an edge whose callee the token names gets it (its callee's last name
    segment is the token's text): ``f.call(this)`` reaches ``f`` through the
    token ``call``, and that position does not name ``f``. The meta dict is
    replaced, not mutated: producers share dict literals across edges.
    """
    token = _callee_name_token(func_node)
    if token is None:
        return
    text = _node_text(token, source)
    position = [token.start_point[0] + 1 + line_offset, token.start_point[1]]
    for edge in edges[first_new:]:
        if edge.edge_type != "calls":
            continue
        name = callee_name_of(
            edge.dst, meta=edge.meta,
            dst_ref_name=edge.dst_ref.name if edge.dst_ref is not None else None,
        )
        if name.rsplit(".", 1)[-1] != text:
            continue
        edge.meta = {**(edge.meta or {}), "callee_token": list(position)}


def _get_enclosing_function(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    global_symbols: dict[str, Symbol],
    symbol_by_position: dict[tuple[str, int, int], Symbol] | None = None,
    line_offset: int = 0,
    around: "Sequence[tree_sitter.Node] | None" = None,
) -> Optional[Symbol]:
    """Walk up the tree to find the enclosing function/method.

    Returns the Symbol for the enclosing function, or None if not inside one.

    Uses symbol_by_position (keyed by file path + start position) for lookup,
    which correctly handles monorepos where multiple files define methods with
    the same name (e.g., CatsController.create in several NestJS sample apps).
    Falls back to a name-keyed global_symbols lookup (same file only) when
    symbol_by_position is unavailable, and, for a function declaration or a
    method, when the position lookup misses.

    For arrow functions passed as callbacks (not assigned to variables), looks up
    the symbol by position using symbol_by_position. This enables call attribution
    for patterns like: app.get('/', (req, res) => { helper(); })

    ``around`` is ``node``'s ancestors, the nearest first
    (:func:`_js_ancestors`); every walk up here reads them by index.
    """
    file_path_str = str(file_path)
    around = _around(node, around)
    for at, current in enumerate(around):
        # ``generator_function_declaration`` (``function* g() {}``) is a named
        # top-level analysis unit like ``function_declaration`` — a call in its
        # body attributes to the generator symbol (WI-zavad call-graph parity).
        if current.type in ("function_declaration", "generator_function_declaration"):
            # Position-based lookup handles duplicate names across files
            if symbol_by_position:
                pos_key = (file_path_str, current.start_point[0] + 1 + line_offset, current.start_point[1])
                sym = symbol_by_position.get(pos_key)
                if sym:
                    return sym
            # Fallback to name-based lookup
            name = _find_name_in_children(current, source)
            if name and name in global_symbols:
                sym = global_symbols[name]
                if sym.path == file_path_str:
                    return sym
            return None  # pragma: no cover

        if current.type == "method_definition":
            # Position-based lookup handles duplicate names across files
            if symbol_by_position:
                pos_key = (file_path_str, current.start_point[0] + 1 + line_offset, current.start_point[1])
                sym = symbol_by_position.get(pos_key)
                if sym:
                    return sym
            # Fallback to name-based lookup
            name = _find_name_in_children(current, source)
            if name:
                class_ctx = _get_class_context(current, source, around[at + 1:])
                if class_ctx:
                    full_name = f"{class_ctx}.{name}"
                    if full_name in global_symbols:
                        sym = global_symbols[full_name]
                        if sym.path == file_path_str:
                            return sym
            return None  # pragma: no cover

        # Arrow functions and const-bound function expressions / generator
        # expressions - try variable assignment first, then position lookup.
        # (WI-zavad: ``const f = function () {}`` / ``function* () {}`` attribute
        # their body calls to the variable-named symbol, like arrow functions.)
        if current.type in ("arrow_function", "function_expression", "generator_function"):
            # First, find a variable_declarator this expression is bound under
            # (an assigned fn, or a callback inside one), collecting the
            # function nodes on the way.
            path_fns = [current]
            for up in range(at + 1, len(around)):
                parent = around[up]
                if parent.type == "pair" and symbol_by_position and parent.child_by_field_name(
                    "value",
                ) in path_fns:
                    # ``{ k: (a) => g(a, (x) => h(x)) }``: the function bound
                    # to the key is a symbol positioned at that function
                    # (WI-tobuf part 2), the innermost holder a declarator
                    # would otherwise be credited for.
                    key = (file_path_str, path_fns[-1].start_point[0] + 1 + line_offset, path_fns[-1].start_point[1])
                    if key in symbol_by_position:
                        return symbol_by_position[key]
                if parent.type == "variable_declarator":
                    # INV-midag: the declarator's symbol is positioned at the
                    # OUTERMOST function node between it and the call: the
                    # outer arrow of ``const f = (a) => g(a, (x) => h(x))``, the
                    # callback of ``var server = make(function () {...})``, the
                    # IIFE of ``var Typeahead = (function () {...})()``. It is
                    # found by that POSITION, not by the declarator's NAME in
                    # the name-keyed global registry: by name, a name bound
                    # twice in a file (``var server`` in two test blocks) or
                    # an IIFE sharing the name of the constructor it returns
                    # would resolve to the wrong function.
                    if symbol_by_position:
                        # The declarator's own symbol first: a module object
                        # (``const logger = { info: (m) => ... }``) is a
                        # ``variable`` positioned at the declarator, and every
                        # call inside it is credited there.
                        key = (file_path_str, parent.start_point[0] + 1 + line_offset, parent.start_point[1])
                        if key in symbol_by_position:
                            return symbol_by_position[key]
                        for fn in reversed(path_fns):
                            key = (file_path_str, fn.start_point[0] + 1 + line_offset, fn.start_point[1])
                            if key in symbol_by_position:
                                return symbol_by_position[key]
                    else:  # pragma: no cover - every production caller passes the index
                        for child in parent.children:
                            if child.type == "identifier":
                                name = _node_text(child, source)
                                if name in global_symbols:
                                    sym = global_symbols[name]
                                    if sym.path == file_path_str:
                                        return sym
                    break
                # Don't go too far up
                if parent.type in ("lexical_declaration", "variable_declaration", "program"):
                    break
                if parent.type in ("arrow_function", "function_expression", "generator_function"):
                    path_fns.append(parent)

            # If not assigned to variable, try position-based lookup
            # This handles callback arrow functions like route handlers.
            # The key carries ``line_offset`` like every other branch. Without
            # it a .vue/.svelte callback's key would name a line ``offset``
            # lines above, so its calls would go to whatever callback started
            # there, or, when none did, to the enclosing function or the file
            # (WI-pizan).
            if symbol_by_position:
                arrow_line = current.start_point[0] + 1 + line_offset
                arrow_col = current.start_point[1]
                position_key = (file_path_str, arrow_line, arrow_col)
                if position_key in symbol_by_position:
                    return symbol_by_position[position_key]

            # Not found by position - continue walking up to find containing
            # named function (e.g., callback inside a named function)
            # Don't return None here; let the loop continue
    return None  # pragma: no cover


# ---------------------------------------------------------------------------
# Registration usage contexts (WI-movur)
# ---------------------------------------------------------------------------
#
# A call that hands a LOCAL function to a library (``app.use(auth)``,
# ``ipcMain.handle('ch', h)``, ``program.command('x').action(run)``) gives the
# function a caller the repository does not contain. The analyzer records the
# FACT as a ``kind="call"`` UsageContext; which calls are a middleware, a
# command or an IPC handler is said by the ``usage:`` rows of the framework
# files, and ``framework_patterns.usage_row_names_call`` is the emission gate,
# so no call name is listed here.


def _registration_receiver(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The receiver of a registration call, as written, with calls collapsed.

    An identifier or ``this`` is itself; a member is its object's receiver
    plus ``.<property>``. A CALL in the chain is collapsed: ``f(...)`` reads
    ``f`` and ``x.m(...)`` reads ``x`` (the method dropped), so
    ``program.command('x').description('d')`` reads ``program``,
    ``io.of('/ns')`` reads ``io`` and ``yargs(argv)`` reads ``yargs``. Any
    other expression (a subscript, ``new X()``, a parenthesis) reads ``None``.

    The chain is walked down in a loop (it is as long as the source writes
    it), the properties met on the way kept to be appended to its base.
    """
    properties: list[str] = []
    base = ""  # every exit from the loop below that does not return sets it
    while True:
        if node.type in ("identifier", "this"):
            base = _node_text(node, source)
            break
        if node.type == "member_expression":
            obj = node.child_by_field_name("object")
            prop = node.child_by_field_name("property")
            if obj is None or prop is None or prop.type != "property_identifier":
                return None
            properties.append(_node_text(prop, source))
            node = obj
            continue
        fn = node.child_by_field_name("function") if node.type == "call_expression" else None
        if fn is not None and fn.type == "identifier":
            base = _node_text(fn, source)
            break
        inner = fn.child_by_field_name("object") if (
            fn is not None and fn.type == "member_expression"
        ) else None
        if inner is None:
            return None
        node = inner
    if not properties:
        return base
    return ".".join([base, *reversed(properties)]) if base else None


def _registration_call_name(
    call: "tree_sitter.Node",
    source: bytes,
    namespace_imports: dict[str, str],
    named_imports: dict[str, str],
    named_import_originals: dict[str, str],
) -> str | None:
    """The ``context_name`` of a registration call, or ``None``.

    A member call is ``<receiver>.<method>`` (:func:`_registration_receiver`).
    A bare callee is written as its IMPORT, so a row can anchor on the
    library and not on a local name: a default / namespace / ``require``
    binding as the module specifier (``const mount = require('koa-mount');
    mount(p, f)`` -> ``koa-mount``), a named import as
    ``<module>.<exported name>``. A bare callee bound by no import is ``None``.
    """
    fn = _called(call)
    if fn is None:  # pragma: no cover - defensive: a call always has a callee
        return None
    if fn.type == "identifier":
        name = _node_text(fn, source)
        if name in namespace_imports:
            return namespace_imports[name]
        if name in named_imports:
            return f"{named_imports[name]}.{named_import_originals.get(name, name)}"
        return None
    if fn.type != "member_expression":
        return None
    obj = fn.child_by_field_name("object")
    prop = fn.child_by_field_name("property")
    if obj is None or prop is None or prop.type != "property_identifier":
        return None
    receiver = _registration_receiver(obj, source)
    return f"{receiver}.{_node_text(prop, source)}" if receiver else None


def _receiver_bindings(
    tree_root: "tree_sitter.Node",
    source: bytes,
    namespace_imports: dict[str, str],
    named_imports: dict[str, str],
) -> dict[str, dict[str, str]]:
    """What each name of a file was bound to, for a registration's metadata.

    ``const app = express()`` -> ``{"receiver_source": "express()",
    "receiver_module": "express"}`` when ``express`` is an import; ``new
    Router()`` -> ``"new Router()"``; an imported name -> ``"import"``. A name
    declared twice with different values is left out. No row reads this
    today (a ``usage:`` row matches only kind, name and position): it is for
    the reader of the map and for a matcher that may read metadata later.
    """
    imports = {**named_imports, **namespace_imports}
    bound: dict[str, dict[str, str]] = {
        name: {"receiver_source": "import", "receiver_module": module}
        for name, module in imports.items()
    }
    conflicting: set[str] = set()
    for node in iter_tree(tree_root):
        if node.type != "variable_declarator":
            continue
        name_node = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name_node is None or name_node.type != "identifier" or value is None:
            continue
        name = _node_text(name_node, source)
        if name in imports:
            continue
        if value.type == "call_expression":
            callee = value.child_by_field_name("function")
            fact = {"receiver_source": f"{_node_text(callee, source)}()"} if callee is not None else {}
        elif value.type == "new_expression":
            callee = value.child_by_field_name("constructor")
            fact = {"receiver_source": f"new {_node_text(callee, source)}()"} if callee is not None else {}
        else:
            continue
        if callee is not None:
            root = _registration_receiver(callee, source)
            module = imports.get((root or "").split(".")[0])
            if module is not None:
                fact["receiver_module"] = module
        if name in bound and bound[name] != fact:
            conflicting.add(name)
        bound[name] = fact
    for name in conflicting:
        del bound[name]
    return bound


def _emit_anon_callback_reference_edges(
    call_node: "tree_sitter.Node",
    args_node: Optional["tree_sitter.Node"],
    current_function: Optional[Symbol],
    symbol_by_position: Optional[dict[tuple[str, int, int], Symbol]],
    file_path: Path,
    line_offset: int,
    run: AnalysisRun,
    edges: list[Edge],
) -> None:
    """Emit a companion ``references`` edge from *current_function* to each
    inline anonymous-callback argument of *call_node* (WI-zavad) so the
    anonymous callback symbols are not dead-code false-positives.

    The bare-identifier callback-reference path covers only *named* callbacks;
    inline anonymous ones (``foo(() => {})``, ``new Promise(cb)``) need this.
    Gated on ``meta.anonymous`` so it fires ONLY for the anonymous-callback
    symbols (:func:`_classify_anon_function`) — never for a route-handler or
    variable-bound arrow that happens to occupy the same source position
    (those have edges of their own; this
    avoids minting a spurious ``file -> route_handler`` reference that would
    shift in-degree/centrality for every Express inline route handler).
    """
    if (
        args_node is not None
        and symbol_by_position is not None
        and current_function is not None
    ):
        for arg in args_node.children:
            if arg.type not in (
                "arrow_function", "function_expression", "generator_function",
            ):
                continue
            cb_sym = symbol_by_position.get((
                str(file_path),
                arg.start_point[0] + 1 + line_offset,
                arg.start_point[1],
            ))
            if (
                cb_sym is not None
                and (cb_sym.meta or {}).get("anonymous") is True
                and cb_sym.id != current_function.id
            ):
                edges.append(Edge.create(
                    src=current_function.id,
                    dst=cb_sym.id,
                    edge_type="references",
                    line=call_node.start_point[0] + 1 + line_offset,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="callback_argument_reference",
                ))


def _extract_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    lang: str,
    run: AnalysisRun,
    global_symbols: dict[str, Symbol],
    global_classes: dict[str, Symbol],
    line_offset: int = 0,
    namespace_imports: dict[str, str] | None = None,
    resolver: NameResolver | None = None,
    class_resolver: NameResolver | None = None,
    symbol_by_position: dict[tuple[str, int, int], Symbol] | None = None,
    named_imports: dict[str, str] | None = None,
    symbols_by_name: dict[str, list[Symbol]] | None = None,
    module_symbol: Symbol | None = None,
    named_import_originals: dict[str, str] | None = None,
    file_symbols: list[Symbol] | None = None,
    module_objects: frozenset[str] = frozenset(),
    package_index: "_JsPackageIndex | None" = None,
    registration_contexts: list[UsageContext] | None = None,
    import_scope: ImportScope | None = None,
    files_by_rel: dict[str, str] | None = None,
    import_scopes: dict[str, ImportScope] | None = None,
) -> list[Edge]:
    """Extract edges from a parsed tree (pass 2).

    When ``registration_contexts`` is given, every call that hands a local
    function to a library call a ``usage:`` row names is also recorded there
    as a registration UsageContext (``_record_registrations``, WI-movur).

    Binds a call only on this file's own evidence and emits every other
    call unresolved with the facts the shared pass reads (ADR-0064; the
    module docstring's Call-Site Resolution). ``import_scope`` is the file's
    table (``_import_scopes``); ``files_by_rel`` maps a table module to the
    path this analyzer's symbols carry, for ``new`` through an import, and
    ``import_scopes`` is every file's table, for ``new`` of a class a barrel
    file passes on.
    Uses iterative traversal to avoid RecursionError on deeply nested code.
    Uses symbol_by_position to attribute calls inside callback arrow functions.

    Handles:
    - Direct calls: helper(), ClassName()
    - Method calls: this.method(), variable.method() (with type inference)
    - Namespace calls: alias.func(), alias.Class() (via namespace_imports)
    - Object instantiation: new ClassName()

    Type inference tracks types from:
    - Constructor calls: const client = new Client() -> client has type Client
    - Function parameters (TypeScript): function process(client: Client) -> client has type Client
    - Function returns: const client = getClient() -> client has type Client,
      when the in-repo callee is a function/method whose return-type
      annotation names a known class

    Import-path disambiguation (INV-013): when several files declare one
    class name (NestJS monorepos), the import names the file; for a call that
    is the shared pass's to read from the table, for ``new`` the analyzer's.

    External bindings (WI-jomik): a callee reached through a binding of a
    module ``package_index`` positively shows external (a Node core module or a
    declared registry package, ``_bare_specifier_is_external``) is that
    module's and never an in-repo symbol: a method on a receiver whose type
    is a named import from one (``new Subject()`` from ``rxjs``) gets the
    unresolved edge with the module as hint. A binding of any module that is
    no file of the repository is absent from the table, so nothing binds its
    members in-repo either.
    """
    if namespace_imports is None:
        namespace_imports = {}
    if resolver is None:  # pragma: no cover - defensive
        resolver = NameResolver(global_symbols)
    if class_resolver is None:  # pragma: no cover - defensive
        class_resolver = NameResolver(global_classes)
    _caller_path = str(file_path)

    def _external_module(specifier: str | None) -> bool:
        return (
            specifier is not None and package_index is not None
            and _bare_specifier_is_external(specifier, file_path, package_index)
        )

    # File-anchored edges (imports, requires) start at the file symbol the
    # caller hands in (WI-rolub). Minting ``make_file_id(lang, ...)`` here
    # instead would name a ``javascript:`` file for a JavaScript ``<script>``
    # block of a component whose one file symbol is ``typescript:``, and the
    # orchestrator would then synthesize a second file node for that dangling
    # src.
    file_id = (
        module_symbol.id if module_symbol is not None
        else make_file_id(lang, str(file_path))
    )
    # WI-sofuh: this file's own symbols by name, for the scope binder. The
    # multi-file pass hands them in; a single-file caller's registry IS the file.
    _file_symbols_by_name: dict[str, list[Symbol]] = {}
    for _fs in (
        file_symbols if file_symbols is not None else global_symbols.values()
    ):
        if _fs.path == _caller_path:
            _file_symbols_by_name.setdefault(_fs.name, []).append(_fs)
    ancestors = _js_ancestors(tree.root_node)
    binder = _ScopeBinder(source, _file_symbols_by_name, line_offset, ancestors)
    # ADR-0064: what this file's imports bind, by file (``_import_scopes``).
    # A single-file caller hands none: no name is then bound to another file.
    scope = (
        import_scope if import_scope is not None
        else ImportScope(module_kind=MODULES_ARE_FILES)
    )

    def _declares_class(file: str, name: str) -> bool:
        """Whether the table's module ``file`` declares a class ``name``."""
        path = (files_by_rel or {}).get(file)
        return any(
            s.kind == "class" and s.path == path for s in (symbols_by_name or {}).get(name, ())
        )

    def _file_classes(name: str) -> list[Symbol]:
        return [s for s in _file_symbols_by_name.get(name, ()) if s.kind == "class"]

    def _enclosing_class_symbol(name: str, line: int) -> Symbol | None:
        """The innermost class of this file named ``name`` whose body holds
        ``line``: the class a ``this`` / ``super`` call is written in."""
        around = [
            c for c in _file_classes(name)
            if c.span is not None and c.span.start_line <= line <= c.span.end_line
        ]
        return max(around, key=lambda c: c.span.start_line) if around else None  # type: ignore[union-attr]

    def _member_of(cls: Symbol, member: str) -> Symbol | None:
        """The member ``member`` declared in the body of ``cls`` (this file),
        found by position: the evidence a call on that type has in hand."""
        span = cls.span
        found = [
            s for s in _file_symbols_by_name.get(f"{cls.name}.{member}", ())
            if span is not None and s.span is not None
            and span.start_line <= s.span.start_line <= span.end_line
        ]
        return found[0] if len(found) == 1 else None

    def _member_of_file_type(type_name: str, member: str) -> Symbol | None:
        """``member`` of the one class of this file named ``type_name``."""
        classes = _file_classes(type_name)
        return _member_of(classes[0], member) if len(classes) == 1 else None

    def _resolve_value_ref(ref: "tree_sitter.Node", name: str) -> Symbol | None:
        """The symbol a bare identifier used as a VALUE names (WI-sofuh).

        A function passed (``xs.map(helper)``), stored (``{onClick: h}``,
        ``obj.h = h``) or written shorthand (``{h}``). The enclosing scopes
        decide first, exactly as for a direct call; only a name no scope in
        this file binds falls through to the import, same-package and
        name-keyed lookups.
        """
        binding = binder.bind(ref, name)
        if binding is not None:
            if binding[0] == _BOUND_SYMBOL:
                return binding[1]
            if binding[0] == _BOUND_LOCAL:
                return None
        elif name in JS_BUILTIN_NAMES:
            return None
        target: Symbol | None = None
        import_module = (named_imports or {}).get(name)
        if import_module and symbols_by_name:
            target = _disambiguate_by_import(
                import_module, file_path, name, symbols_by_name,
            )
        if target is None and symbols_by_name:
            target = _same_package_candidate(file_path, name, symbols_by_name)
        if target is None:
            target = global_symbols.get(name)
        if target is None:  # pragma: no cover - defensive resolver fallback
            lookup_result = resolver.lookup(name, caller_path=_caller_path)
            if lookup_result.found and lookup_result.symbol is not None:
                target = lookup_result.symbol
        return target

    _bindings_memo: list[dict[str, dict[str, str]]] = []

    def _registration_handlers(
        arg: "tree_sitter.Node", position: str, depth: int = 0,
    ) -> Iterator[tuple[str, Symbol]]:
        """The local functions an argument hands over, with their positions.

        A bare identifier naming a repository function or method (resolved
        as every value reference is, ``_resolve_value_ref``); an inline
        function the analyzer already made a symbol of (``_cb_<method>``,
        found by position); and, one level into an option object or an
        array, the same under ``<position>.<key>`` / ``<position>[<i>]``
        (``server.ext({method: h})`` -> ``args[0].method``,
        ``{preHandler: [a]}`` -> ``args[1].preHandler[0]``). An inline
        function with no symbol is not recorded; one bound to an
        object-literal key has a symbol named after the key, and is.
        """
        if arg.type == "identifier":
            target = _resolve_value_ref(arg, _node_text(arg, source))
            if (
                target is not None
                and target.kind in ("function", "method")
                and not _is_cross_package(file_path, target.path)
            ):
                yield position, target
        elif arg.type in ("arrow_function", "function_expression", "function", "generator_function"):
            sym = (symbol_by_position or {}).get((
                str(file_path), arg.start_point[0] + 1 + line_offset, arg.start_point[1],
            ))
            if sym is not None and sym.kind == "function":
                yield position, sym
        elif depth < 2 and arg.type == "array":
            elements = [c for c in arg.children if c.is_named and c.type != "comment"]
            for index, element in enumerate(elements):
                yield from _registration_handlers(element, f"{position}[{index}]", depth + 1)
        elif depth < 2 and arg.type == "object":
            for pair in arg.children:
                key = pair.child_by_field_name("key") if pair.type == "pair" else None
                value = pair.child_by_field_name("value") if pair.type == "pair" else None
                if key is None or value is None or key.type not in ("property_identifier", "string"):
                    continue
                key_text = _node_text(key, source).strip("'\"")
                yield from _registration_handlers(value, f"{position}.{key_text}", depth + 1)

    def _names_repository_code(edge: Edge) -> bool:
        """Whether a call's edge says its callee is the repository's, on this
        file's evidence: bound here (a local symbol),
        or reported with a fact that points into the repository: the
        enclosing class (``this.m()``), a qualifier (emitted only for a class
        or binding of the repository), a receiver typed by a class this file
        declares or its table binds, or a bare name its table binds."""
        if edge.is_resolved:
            return not edge.dst.endswith(":unresolved") and ":0-0:" not in edge.dst
        meta = edge.meta or {}
        if meta.get("enclosing_class") or meta.get("qualifier"):
            return True
        hint = meta.get("receiver_type_hint")
        if hint:
            head = without_type_arguments(str(hint)).partition(".")[0]
            return bool(
                scope.named(head) or scope.namespace(head) or _file_classes(head)
            )
        return (
            meta.get("call_construct") != "method"
            and scope.named(edge.dst.rsplit(":", 2)[-2]) is not None
        )

    def _record_registrations(
        call: "tree_sitter.Node", args_node: "tree_sitter.Node", edges_from: int,
    ) -> None:
        """Record a registration UsageContext per local function ``call`` hands
        to a LIBRARY call that a ``usage:`` row names (WI-movur).

        The gate is ``usage_row_names_call``, asked for the call name and then
        for each argument's position: no call name is listed in the analyzer,
        so a new row is enough to make a call recorded, and only the
        argument a row is about is. The callee
        must not be repository code (``_names_repository_code``), which this
        pass reads off the call's own edges whether it bound the call or
        handed it to the shared pass: which of the two it does may change,
        and handler detection must not change with it.
        The positional handler of an
        Express-style route call is the route extractor's
        (``_extract_express_usage_contexts``) and is not recorded twice; its
        option objects are (``{preHandler: [...]}``).
        """
        if registration_contexts is None:  # pragma: no cover - the caller checks
            return
        name = _registration_call_name(
            call, source, namespace_imports or {}, named_imports or {},
            named_import_originals or {},
        )
        if name is None or not usage_row_names_call(name, "javascript"):
            return
        call_line = call.start_point[0] + 1 + line_offset
        if any(
            e.edge_type == "calls" and e.line == call_line and _names_repository_code(e)
            for e in edges[edges_from:]
        ):
            return
        route_call = _detect_route_call(call, source)[0] is not None
        args = [a for a in args_node.children if a.is_named and a.type != "comment"]
        first_string = next(
            (_node_text(a, source).strip("'\"`") for a in args if a.type == "string"), None,
        )
        callee = _called(call)
        if callee is not None and callee.type == "identifier":
            receiver, method = "", _node_text(callee, source)
        else:
            receiver, _, method = name.rpartition(".")
        if not _bindings_memo:
            _bindings_memo.append(_receiver_bindings(
                tree.root_node, source, namespace_imports or {}, named_imports or {},
            ))
        binding = _bindings_memo[0].get(receiver.split(".")[0], {}) if receiver else {}
        for index, arg in enumerate(args):
            if route_call and arg.type != "object":
                continue
            for position, handler in _registration_handlers(arg, f"args[{index}]"):
                # A row names the call AT this argument (a row with no
                # position takes any): ``yargs.command``'s builder at
                # args[2] is not recorded when the rows are about args[3].
                if not usage_row_names_call(name, "javascript", position):
                    continue
                metadata: dict[str, Any] = {
                    "receiver": receiver or None,
                    "method": method,
                    "first_string_arg": first_string,
                    **binding,
                }
                registration_contexts.append(UsageContext.create(
                    kind="call",
                    context_name=name,
                    position=position,
                    path=str(file_path),
                    span=Span(
                        start_line=call_line,
                        end_line=call.end_point[0] + 1 + line_offset,
                        start_col=call.start_point[1],
                        end_col=call.end_point[1],
                    ),
                    symbol_ref=handler.id,
                    metadata=metadata,
                ))

    def _emit_value_reference(
        site: "tree_sitter.Node", value_node: "tree_sitter.Node", evidence: str,
    ) -> None:
        """A ``references`` edge to the function a bare identifier in value
        position names, from the enclosing function or the module.

        Shared by the object-literal arms and by the function values stored
        in bindings and arrays (META-mino). A name that resolves to no
        function, to the referencing function itself, or across an npm
        package boundary names nothing.
        """
        target = _resolve_value_ref(value_node, _node_text(value_node, source))
        if (
            target is None
            or target.kind not in ("function", "method")
            or _is_cross_package(file_path, target.path)
        ):
            return
        current_function = _get_enclosing_function(
            site, source, file_path, global_symbols,
            symbol_by_position, line_offset, around=ancestors(site),
        ) or module_symbol
        if current_function is not None and target.id != current_function.id:
            edges.append(Edge.create(
                src=current_function.id,
                dst=target.id,
                edge_type="references",
                line=site.start_point[0] + 1 + line_offset,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=evidence,
            ))

    def _emit_bound_value_reference(
        pair: "tree_sitter.Node", field_name: str = "value", is_entered: bool = False,
    ) -> None:
        """The ``references`` edge to the function an object-literal key or an
        assignment binds inline (``{ create: function () {} }``, ``o.create =
        function () {}``; WI-tobuf part 2), from
        the enclosing function or the module: what ``{ create: make }``
        already gets, so the function and what it calls stay reachable from
        the code that builds the object.

        ``is_entered``: the edge is one taint crosses
        (``edge_types.is_callback_registration``). An assigned function is
        entered when the assignment registers a handler, and when it is
        written inside another function, whose variables it uses."""
        value = pair.child_by_field_name(field_name)
        if value is None or value.type not in _JSTS_BOUND_FUNCTION_VALUES or symbol_by_position is None:
            return
        target = symbol_by_position.get((
            str(file_path), value.start_point[0] + 1 + line_offset, value.start_point[1],
        ))
        if target is None or (target.meta or {}).get("anonymous") is True:
            return
        holder = _get_enclosing_function(
            pair, source, file_path, global_symbols, symbol_by_position, line_offset, around=ancestors(pair),
        ) or module_symbol
        if holder is not None and holder.id != target.id:
            edges.append(Edge.create(
                src=holder.id,
                dst=target.id,
                edge_type="references",
                line=pair.start_point[0] + 1 + line_offset,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=(
                    "callback_argument_reference"
                    if is_entered or (field_name == "right" and holder is not module_symbol)
                    else "object_field_reference"),
            ))

    edges: list[Edge] = []
    # Variable types for type inference: var_name -> class_name. A local or a
    # parameter closes with the function that binds it (``ScopedVarTypes``,
    # INV-zabud); a binding outside every function is seen by all of them.
    var_types = ScopedVarTypes()
    # INV-misup: the catalogue module of a ``new``-constructed local, keyed by
    # variable name, beside ``var_types`` (which keeps the bare class name for
    # in-repo resolution). Only catalogued constructors land here. Scoped the
    # same way.
    var_ctor_modules = ScopedVarTypes()
    # ``this.<name>`` receivers: what each class says its members hold
    # (``_class_member_types``), read once per class.
    member_types: dict[tuple[int, int], dict[str, str]] = {}

    def _this_member_type(site: "tree_sitter.Node", member: str) -> str | None:
        cls = _enclosing_class_node(site, ancestors(site))
        if cls is None:
            return None
        key = (cls.start_byte, cls.end_byte)
        if key not in member_types:
            member_types[key] = _class_member_types(
                cls, source, lambda alias: scope.namespace(alias) is not None,
            )
        return member_types[key].get(member)

    def _class_expression_member(cls: "tree_sitter.Node", member: str) -> Symbol | None:
        """The method ``member`` of the class expression ``cls``, found by
        position: its symbol is named ``member`` alone (no class symbol is
        made for a class expression)."""
        found = [
            (symbol_by_position or {}).get((
                str(file_path), m.start_point[0] + 1 + line_offset, m.start_point[1],
            ))
            for m in cls.child_by_field_name("body").named_children  # type: ignore[union-attr]
            if m.type == "method_definition" and _find_name_in_children(m, source) == member
        ]
        return found[0] if len(found) == 1 else None

    for node in iter_tree(tree.root_node):
        var_types.close_scopes_before(node)
        var_ctor_modules.close_scopes_before(node)
        if node.type in _JS_FUNCTION_SCOPES:
            var_types.open_scope(node)
            var_ctor_modules.open_scope(node)
        # Import statements
        if node.type == "import_statement":
            for child in node.children:
                if child.type == "string":
                    # WI-fiham: the call path's spelling, scheme dropped.
                    module_name = _strip_import_scheme(
                        _node_text(child, source).strip("'\""))
                    # An empty specifier (``''``, a bare ``node:``) names no
                    # module: no edge, rather than a dst with an empty path
                    # slot (WI-sagur).
                    if module_name:
                        edges.append(Edge.create(
                            src=file_id,
                            dst=f"{lang}:{module_name}:0-0:module:module",
                            edge_type="imports",
                            line=node.start_point[0] + 1 + line_offset,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="import_static",
                        ))
                    break

        # Function/method declarations - extract parameter types for type inference
        # (incl. generator declarations/expressions — WI-zavad parity)
        elif node.type in (
            "function_declaration", "method_definition", "arrow_function",
            "generator_function_declaration", "generator_function",
        ):
            param_types = _extract_param_types(node, source)
            # Parameter types, for method call resolution inside the function.
            for param_name, param_type in param_types.items():
                var_types[param_name] = param_type

        # Call expressions
        elif node.type == "call_expression":
            # WI-nolut: the edges THIS call produces start here, so the io_mode
            # stamp at the end of the branch decorates exactly them.
            _edges_before_call = len(edges)
            func_node = None
            args_node = None
            for child in node.children:
                if child.type == "identifier":
                    func_node = child
                elif child.type in ("member_expression", "subscript_expression"):
                    # WI-vipos: ``obj['m'](x)`` is a member call too.
                    func_node = child
                elif child.type in _MISPLACED_OPERATORS:
                    under = _called(node)
                    if under is not None and under.type in (
                        "identifier", "member_expression", "subscript_expression",
                    ):
                        func_node = under
                elif child.type == "arguments":
                    args_node = child

            # IIFE companion edge (WI-zavad). When a call's
            # callee is a parenthesized anonymous function ``(function(){})()``,
            # emit a ``calls`` edge from the enclosing scope to the IIFE symbol
            # (it runs immediately at load) so the IIFE symbol is not a dead-code
            # false-positive and its invocation is visible in the graph.
            iife_callee = node.child_by_field_name("function")
            if (
                iife_callee is not None
                and iife_callee.type == "parenthesized_expression"
                and symbol_by_position is not None
            ):
                for inner in iife_callee.children:
                    if inner.type in (
                        "arrow_function", "function_expression",
                        "generator_function",
                    ):
                        iife_sym = symbol_by_position.get((
                            str(file_path),
                            inner.start_point[0] + 1 + line_offset,
                            inner.start_point[1],
                        ))
                        if iife_sym is not None and (iife_sym.meta or {}).get("anonymous") is True:
                            enclosing = _get_enclosing_function(
                                node, source, file_path, global_symbols,
                                symbol_by_position, line_offset, around=ancestors(node),
                            ) or module_symbol
                            if enclosing is not None:
                                edges.append(Edge.create(
                                    src=enclosing.id,
                                    dst=iife_sym.id,
                                    edge_type="calls",
                                    line=node.start_point[0] + 1 + line_offset,
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    evidence_type="ast_call_direct",
                                    resolved_by=resolved_by.LEXICAL_SCOPE,
                                ))
                        break

            # Require calls
            if func_node and func_node.type == "identifier":
                func_name = _node_text(func_node, source)
                if func_name == "require" and args_node:
                    for arg in args_node.children:
                        if arg.type == "string":
                            # WI-fiham: the call path's spelling, scheme dropped.
                            module_name = _strip_import_scheme(
                                _node_text(arg, source).strip("'\""))
                            if module_name:  # ``require('')``: no module (WI-sagur)
                                edges.append(Edge.create(
                                    src=file_id,
                                    dst=f"{lang}:{module_name}:0-0:module:module",
                                    edge_type="imports",
                                    line=node.start_point[0] + 1 + line_offset,
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    evidence_type="require_static",
                                ))
                            break
                        elif arg.type == "identifier":
                            var_name = _node_text(arg, source)
                            dst_id = f"{lang}:<dynamic:{var_name}>:0-0:module:module"
                            edge = Edge.create(
                                src=file_id,
                                dst=dst_id,
                                edge_type="imports",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="require_dynamic",
                            )
                            edges.append(edge)
                            break
                else:
                    # Regular function call - use resolver for suffix matching
                    # Skip JS built-in names to prevent false edges to
                    # user-defined functions that shadow built-ins
                    # (e.g., Number(x) → React component named Number).
                    # WI-sofuh: the scopes enclosing the call decide first.
                    # A parameter or local VALUE (``local``) is a callee the
                    # analyzer cannot name; python's INV-foluz arm refuses it
                    # for the same reason, and writing its bare name into a
                    # placeholder would let the catalogue's short-name gate
                    # read ``function f(exec) { exec(c) }`` as
                    # ``child_process.exec``.
                    _binding = binder.bind(func_node, func_name)
                    # WI-riloj: a ``const`` holding a function of this file
                    # (``const h = target; h()``) is a call of that function;
                    # a local such ``const`` binds as a value otherwise, a
                    # module one as its variable node, which leads nowhere.
                    if _binding is not None and (
                        _binding[0] == _BOUND_LOCAL
                        or (_binding[1] is not None and _binding[1].kind == "variable")
                    ):
                        _held = binder.const_function(func_node, func_name)
                        if _held is not None:
                            _binding = (_BOUND_SYMBOL, _held)
                    _bound_kind = _binding[0] if _binding is not None else None
                    # A module object bound by ``import m from 'x'`` /
                    # ``import * as m`` / ``const m = require('x')`` and then
                    # CALLED: its callee is that module's default export.
                    _called_module = (
                        namespace_imports.get(func_name)
                        if _bound_kind == _BOUND_IMPORT
                        and func_name not in (named_imports or {})
                        else None
                    )
                    if _bound_kind == _BOUND_LOCAL:
                        pass  # a value bound in scope — not resolvable by name
                    elif _binding is None and func_name in JS_BUILTIN_NAMES:
                        # Skip JS built-in names to prevent false edges to
                        # user-defined functions in OTHER files that shadow
                        # built-ins (e.g., Number(x) → React component named
                        # Number). A declaration in this file's scope is bound
                        # above it and resolves normally.
                        pass
                    elif (current_function := (_get_enclosing_function(node, source, file_path, global_symbols, symbol_by_position, line_offset, around=ancestors(node)) or module_symbol)):
                        callee = None
                        if _binding is not None and _binding[0] == _BOUND_SYMBOL:
                            # Proven by position: the declaration this call
                            # site sees (hoisting, nested functions, the
                            # file's module scope).
                            callee = _binding[1]
                        # ADR-0064: a name the file imports from a file of
                        # the repository is the shared pass's to bind: the
                        # table (``_import_scopes``) says which file and
                        # which name. Nothing here looks a callee up by its
                        # name among the repository's declarations: the
                        # same npm package, the run-wide resolver and the
                        # import-path match are no reasons to bind.
                        _in_table = (
                            callee is None and _bound_kind == _BOUND_IMPORT
                            and scope.named(func_name) is not None
                        )
                        if callee is not None:
                            edge = Edge.create(
                                src=current_function.id,
                                dst=callee.id,
                                edge_type="calls",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                resolution_score=_JS_ROUTE_SCORE_EXACT,
                                resolved_by=resolved_by.LEXICAL_SCOPE,
                            )
                            edges.append(edge)
                        elif _in_table:
                            # The LOCAL name: the table is keyed by it
                            # (``import {helper as h}``; ``h()``), and a
                            # default import's binding names the default
                            # export's declaration.
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, func_name,
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                                module_hint=_normalize_import_module_hint(
                                    (named_imports or {}).get(func_name)
                                    or namespace_imports[func_name]
                                ),
                            ))
                        elif (named_imports or {}).get(func_name):
                            # WI-banaf: when a named-imported function is
                            # called but doesn't resolve to an intra-repo
                            # symbol (the common case for Node/browser
                            # built-ins like ``existsSync`` from ``node:fs``),
                            # emit an unresolved-call edge with the import
                            # path as the module hint. The io-boundaries
                            # layer matches the callee name against the
                            # JavaScript catalog and tags the edge.
                            #
                            # WI-kujom: prefer the original imported name
                            # (``writeFile``) over the local alias (``wf``)
                            # when ``import { writeFile as wf }`` was used.
                            # Cross-language linkers and io-boundary catalogs
                            # key on the canonical name, not the alias.
                            module_hint = _normalize_import_module_hint(
                                named_imports[func_name]
                            )
                            canonical_name = (
                                named_import_originals or {}
                            ).get(func_name, func_name)
                            dst_id = f"{lang}:{module_hint}:0-0:{canonical_name}:unresolved"
                            edge = Edge.create(
                                src=current_function.id,
                                dst=dst_id,
                                edge_type="calls",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                is_resolved=False,
                                dst_ref=ExternalRef(
                                    lang=lang,
                                    module_path=module_hint,
                                    name=canonical_name,
                                ),
                            )
                            edges.append(edge)
                        elif func_name in JS_KNOWN_GLOBAL_CALLS:
                            # Bare global I/O function (``fetch(url)``) that did
                            # not resolve intra-repo and was not imported: emit
                            # an unresolved-call edge whose module hint AND name
                            # are the function itself, matching the catalog's
                            # ``module: fetch, functions: [fetch]`` shape so the
                            # io-boundaries layer can tag the network call
                            # (WI-zavad).
                            dst_id = f"{lang}:{func_name}:0-0:{func_name}:unresolved"
                            edge = Edge.create(
                                src=current_function.id,
                                dst=dst_id,
                                edge_type="calls",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                is_resolved=False,
                                dst_ref=ExternalRef(
                                    lang=lang,
                                    module_path=func_name,
                                    name=func_name,
                                ),
                            )
                            edges.append(edge)
                        elif _called_module is not None:
                            # A called module binding names its module's
                            # ``default`` (WI-fahod), the export a call on it
                            # reaches under ES-module semantics (a CommonJS
                            # ``module.exports`` surfaces as ``default`` there
                            # too), so ``import exec from 'child_process';
                            # exec(p)`` names ``child_process.default`` -- which
                            # no catalogue row is -- not ``child_process.exec``.
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, "default",
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                                module_hint=_normalize_import_module_hint(
                                    _called_module,
                                ),
                            ))
                        elif _binding is None:
                            # A name no scope in this file binds and nothing
                            # imports (WI-fahod): a global, or a declaration
                            # of another script the analyzer cannot see.
                            # Emitting nothing would make the ADR-0017 walk
                            # record an escape where a call stands (no
                            # ``callees_at`` entry). The ``external`` placeholder is python's
                            # INV-foluz residual, emitted for the same reason:
                            # the callee is genuinely unknown, and the call is
                            # still a call.
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, func_name,
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                            ))

                        if callee is not None:
                            # Return type inference: if function has a return
                            # type annotation, track the variable's type
                            if callee.kind in ("function", "method"):
                                ret_name = _extract_jsts_return_type_name(
                                    callee.signature
                                )
                                if (
                                    ret_name and node.parent
                                    and node.parent.type == "variable_declarator"
                                    and node.parent.child_by_field_name("type") is None
                                ):
                                    # Check return type is a known class
                                    class_result = class_resolver.lookup(ret_name)
                                    if class_result.found:
                                        for pc in node.parent.children:
                                            if pc.type == "identifier":
                                                var_types[_node_text(pc, source)] = ret_name
                                                break

            # Method calls: obj.method(), and obj['method']() (WI-vipos)
            if func_node and func_node.type in (
                "member_expression", "subscript_expression",
            ):
                current_function = _get_enclosing_function(node, source, file_path, global_symbols, symbol_by_position, line_offset, around=ancestors(node)) or module_symbol
                if current_function:
                    method_name = None
                    obj_node = None
                    _computed = func_node.type == "subscript_expression"
                    for child in () if _computed else func_node.children:
                        if child.type == "property_identifier":
                            method_name = _node_text(child, source)
                        elif child.is_named and child.type not in (
                            "optional_chain", "comment",
                        ):
                            # The receiver: an identifier, ``this``, a member
                            # chain, or -- INV-misup / WI-nasuf -- ANY other
                            # expression (``new X(..)``, ``f()``, ``a[i]``,
                            # ``(x)``, ``await p``). A receiver the analyzer
                            # cannot name is still a receiver (INV-pirot):
                            # the branches below type what they can and the
                            # terminal placeholder emits for the rest.
                            obj_node = child
                    if _computed:
                        # A computed-property call is a member call too
                        # (WI-vipos). A literal key IS the dotted call and runs
                        # the same cascade; any other key still records the
                        # call, on the ``external`` placeholder with the method
                        # construct, which both catalogue gates refuse
                        # without a module.
                        obj_node = func_node.child_by_field_name("object")
                        method_name = _literal_property_key(
                            func_node.child_by_field_name("index"), source,
                        )
                        if method_name is None:
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, JS_COMPUTED_CALLEE,
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                                call_construct="method",
                            ))

                    if method_name:
                        # The innermost class owns ``this``; a class
                        # EXPRESSION has no class symbol, so its members are
                        # found by position (``_class_expression_member``).
                        _class_node = _enclosing_class_node(node, ancestors(node))
                        _in_expression = _class_node is not None and _class_node.type == "class"
                        current_class_name = (
                            None if _in_expression else _get_class_context(node, source, ancestors(node))
                        )
                        obj_name = _node_text(obj_node, source) if obj_node and obj_node.type == "identifier" else None
                        edge_added = False

                        _line = node.start_point[0] + 1 + line_offset
                        # ADR-0064: a call is bound here only on evidence
                        # JavaScript itself gives and this file holds: a
                        # member of the enclosing class (``this.m()``) or of
                        # the receiver's type, declared in this file. Any
                        # other call goes out with its facts and the shared
                        # pass (inherited_calls) decides from this file's
                        # import table: the type's file, its ancestors.
                        _own_class = (
                            _enclosing_class_symbol(current_class_name, _line)
                            if current_class_name else None
                        )

                        # Case 1: this.method(), super.method(). A class
                        # expression's own member is found by position; one
                        # it does not declare goes out on the placeholder
                        # below: there is no class symbol to walk from.
                        if (
                            obj_node is not None and obj_node.type in ("this", "super")
                            and (_own_class is not None or _in_expression)
                        ):
                            _own_member = (
                                (
                                    _member_of(_own_class, method_name) if _own_class is not None
                                    else _class_expression_member(
                                        _class_node, method_name,  # type: ignore[arg-type]
                                    )
                                )
                                if obj_node.type == "this" else None
                            )
                            if _own_member is not None:
                                edges.append(Edge.create(
                                    src=current_function.id,
                                    dst=_own_member.id,
                                    edge_type="calls",
                                    line=_line,
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    evidence_type="ast_call",
                                    resolution_score=_JS_ROUTE_SCORE_EXACT,
                                    resolved_by=resolved_by.OWN_TYPE,
                                ))
                                edge_added = True
                            elif _own_class is not None:
                                # Inherited, or written on the parent: the
                                # walk starts at exactly this class (its id,
                                # found by position), at its parents for
                                # ``super``.
                                _stub = make_unresolved_edge(
                                    lang, current_function.id, method_name, _line,
                                    PASS_ID, run.execution_id,
                                    enclosing_class=_own_class.name,
                                    super_receiver=obj_node.type == "super",
                                    call_construct="method",
                                )
                                if _stub.meta is not None:
                                    _stub.meta["enclosing_class_id"] = _own_class.id
                                edges.append(_stub)
                                edge_added = True

                        # Case 1b: this.property.method() via constructor injection
                        # Handles NestJS/Angular patterns like this.catsService.create()
                        # where catsService is a constructor-injected dependency
                        elif obj_node and obj_node.type == "member_expression":
                            # Check if it's this.property pattern
                            this_node = None
                            property_name = None
                            for mc in obj_node.children:
                                if mc.type == "this":
                                    this_node = mc
                                elif mc.type == "property_identifier":
                                    property_name = _node_text(mc, source)
                            # If we have this.propertyName and propertyName has a known type
                            type_class_name = (
                                _this_member_type(node, property_name)
                                if this_node and property_name else None
                            )
                            if type_class_name is not None:
                                callee = _member_of_file_type(
                                    without_type_arguments(type_class_name), method_name,
                                )
                                if callee is not None:
                                    edges.append(Edge.create(
                                        src=current_function.id,
                                        dst=callee.id,
                                        edge_type="calls",
                                        line=_line,
                                        origin=PASS_ID,
                                        origin_run_id=run.execution_id,
                                        evidence_type="ast_call",
                                        resolved_by=resolved_by.RECEIVER_TYPE,
                                    ))
                                else:
                                    edges.append(make_unresolved_edge(
                                        lang, current_function.id, method_name, _line,
                                        PASS_ID, run.execution_id,
                                        receiver_type_hint=type_class_name,
                                        call_construct="method",
                                    ))
                                edge_added = True

                        # Case 2: alias.func() via a namespace or default import
                        elif obj_name and obj_name in namespace_imports:
                            import_path = namespace_imports[obj_name]
                            if scope.namespace(obj_name) is not None or scope.named(obj_name) is not None:
                                # A module object (``import * as util``) or a
                                # default export (``import Util from``) of a
                                # file of the repository: the call names its
                                # owner, and the table says which file's.
                                edges.append(make_unresolved_edge(
                                    lang, current_function.id, method_name, _line,
                                    PASS_ID, run.execution_id,
                                    module_hint=_normalize_import_module_hint(import_path),
                                    qualifier=obj_name,
                                    call_construct="method",
                                    stdlib_member_name=method_name in JS_BUILTIN_METHODS,
                                ))
                            else:
                                # WI-vurop: a library's member: an unresolved
                                # edge so io-boundaries can match the catalog
                                # against Node built-ins and third-party HTTP
                                # clients imported via ``import * as fs`` or
                                # ``import axios from 'axios'``.
                                edges.append(_library_member_call(
                                    lang, current_function.id,
                                    _normalize_import_module_hint(import_path),
                                    method_name, _line, run.execution_id,
                                ))
                            edge_added = True

                        # WI-jomik: a receiver whose TYPE is a named import
                        # from an external module (``new Subject()`` from
                        # ``rxjs``, ``s: Subject``) calls that module's method,
                        # not a same-named in-repo one (rxjs
                        # ``subject.subscribe`` must not bind a test object's
                        # ``subscribe``). A catalogued constructor keeps its
                        # own route below (``_named_receiver_module``).
                        elif (
                            obj_name and obj_name in var_types
                            and _external_module(
                                (named_imports or {}).get(var_types[obj_name]),
                            )
                            and _named_receiver_module(
                                obj_name, var_types, var_ctor_modules,
                            ) is None
                        ):
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, method_name,
                                _line,
                                PASS_ID, run.execution_id,
                                module_hint=_normalize_import_module_hint(
                                    (named_imports or {})[var_types[obj_name]],
                                ),
                                receiver_type_hint=var_types[obj_name],
                                call_construct="method",
                            ))
                            edge_added = True

                        # Case 3: variable.method() via type inference. A
                        # type of another file, or a member this file's class
                        # inherits, goes out on the terminal placeholder
                        # below with ``receiver_type_hint`` (after the
                        # catalogue routes have had their look).
                        elif obj_name and obj_name in var_types:
                            callee = _member_of_file_type(var_types[obj_name], method_name)
                            if callee is not None:
                                edge = Edge.create(
                                    src=current_function.id,
                                    dst=callee.id,
                                    edge_type="calls",
                                    line=_line,
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    evidence_type="ast_call",
                                    resolved_by=resolved_by.RECEIVER_TYPE,
                                )
                                edges.append(edge)
                                edge_added = True

                        # Case 3b (WI-pinop): bare global ``Object.method()`` not
                        # shadowed by an import or a locally-typed variable.
                        # Common in browser projects that never import console,
                        # localStorage, navigator, window, document, or Deno.
                        # Emits an unresolved-call edge with the global name as
                        # module hint so the io-boundaries layer can match the
                        # catalog (javascript.yaml uses the same module names).
                        #
                        # Shadowing checks: a named/namespace import or a
                        # typed-parameter/var binding with the same name must
                        # route through the existing cases, never this global
                        # fallback. (Namespace shadowing is guaranteed by the
                        # Case 2 elif — if obj_name is in namespace_imports the
                        # WI-vurop fallback already set edge_added.)
                        if (
                            not edge_added
                            and obj_name
                            and obj_name in JS_KNOWN_GLOBALS
                            and obj_name not in (named_imports or {})
                            and obj_name not in var_types
                        ):
                            edges.append(_library_member_call(
                                lang, current_function.id, obj_name, method_name,
                                node.start_point[0] + 1 + line_offset, run.execution_id,
                            ))
                            edge_added = True

                        # INV-misup: a receiver bound by construction whose
                        # in-repo lookup missed (``ws = new WebSocket(u);
                        # ws.send(x)``) carries the constructor's catalogue
                        # module into the slot. Only a catalogued constructor
                        # reaches ``var_ctor_modules``, so a project class or
                        # an unknown library class never lands a fictional
                        # module here. ``receiver_type_hint`` keeps the bare
                        # class for the Tier-2 linkers, unchanged.
                        # A TypeScript-DECLARED receiver of a catalogued type
                        # (``function go(ws: WebSocket)``, ``const d: Date``)
                        # names the same module a constructed one does --
                        # java's INV-vugon rule: the declaration is evidence.
                        # Read from ``var_types`` (where parameter and
                        # annotation types already land) only when the bare
                        # name IS a catalogued constructor, so a project class
                        # never lands a module here.
                        # The two-step lookup lives in
                        # ``_named_receiver_module`` so the handler-assignment
                        # branch resolves receivers by the SAME rule (WI-dosuh).
                        _ctor_module: str | None = None
                        _ctor_hint: str | None = None
                        if not edge_added and obj_name:
                            _ctor_module = _named_receiver_module(
                                obj_name, var_types, var_ctor_modules,
                            )
                            _ctor_hint = var_types.get(obj_name)
                        if _ctor_module is not None:
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, method_name,
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                                module_hint=_ctor_module,
                                receiver_type_hint=_ctor_hint,
                                call_construct="method",
                            ))
                            edge_added = True

                        # Node's ``promises`` sub-namespace reached as a member
                        # CHAIN (``fs.promises.readFile(p)``; WI-vihop). The
                        # cases above all key on ``obj_name``, which is set only
                        # for a bare identifier, so a two-hop receiver skips
                        # every one of them; without this branch it would land
                        # on the placeholder, leaving the catalogued
                        # ``fs.promises`` / ``dns.promises`` rows unreachable
                        # through the spelling node's own documentation uses.
                        if (
                            not edge_added
                            and obj_node is not None
                            and obj_node.type == "member_expression"
                        ):
                            _prom = _promises_submodule(
                                obj_node, source, namespace_imports,
                            )
                            if _prom is not None:
                                edges.append(_library_member_call(
                                    lang, current_function.id, _prom, method_name,
                                    node.start_point[0] + 1 + line_offset, run.execution_id,
                                ))
                                edge_added = True

                        # INV-misup, inline form: ``new net.Socket().write(d)``
                        # -- the receiver IS the construction.
                        if (
                            not edge_added
                            and obj_node is not None
                            and obj_node.type == "new_expression"
                        ):
                            _inline_module = _new_expression_module(
                                obj_node, source, namespace_imports,
                            )
                            if _inline_module is not None:
                                edges.append(make_unresolved_edge(
                                    lang, current_function.id, method_name,
                                    node.start_point[0] + 1 + line_offset,
                                    PASS_ID, run.execution_id,
                                    module_hint=_inline_module,
                                    call_construct="method",
                                ))
                                edge_added = True

                        # A receiver that NAMES a type or a module: a class
                        # this file declares or imports by name
                        # (``Util.helper()``), or a namespace binding's member
                        # (``ns.Util.helper()``). The owner goes out as
                        # ``qualifier``; which declaration it is, and its
                        # member, are the shared pass's to find. A variable
                        # (anything ``var_types`` types, any local) is no
                        # qualifier.
                        if not edge_added and obj_node is not None:
                            _qualifier: str | None = None
                            if obj_name and obj_name not in var_types:
                                _owner = binder.bind(obj_node, obj_name)
                                if (
                                    (_owner is not None and _owner[0] == _BOUND_SYMBOL
                                     and _owner[1] is not None and _owner[1].kind == "class")
                                    or (_owner is not None and _owner[0] == _BOUND_IMPORT
                                        and scope.named(obj_name) is not None)
                                ):
                                    _qualifier = obj_name
                            elif obj_node.type == "member_expression":
                                _head = obj_node.child_by_field_name("object")
                                _prop = obj_node.child_by_field_name("property")
                                if (
                                    _head is not None and _prop is not None
                                    and _head.type == "identifier"
                                    and scope.namespace(_node_text(_head, source)) is not None
                                ):
                                    _qualifier = _node_text(obj_node, source)
                            if _qualifier is not None:
                                edges.append(make_unresolved_edge(
                                    lang, current_function.id, method_name, _line,
                                    PASS_ID, run.execution_id,
                                    qualifier=_qualifier,
                                    call_construct="method",
                                    stdlib_member_name=method_name in JS_BUILTIN_METHODS,
                                ))
                                edge_added = True

                        # An instance-method call on a receiver nothing above
                        # could type or resolve (``obj.write(x)``) emits the
                        # ``external`` placeholder with ``call_construct:
                        # method``, as python, java, go, rust, scala and swift
                        # do for exactly this case (WI-nasuf). The taint gates
                        # read that stamp (a bare-name sanitizer match is
                        # refused ONLY on it), the io-boundary coverage gate
                        # counts the site, and ``verify_claims`` discloses it as
                        # an ``untyped_receiver`` -- this edge is what keeps
                        # ``analyzer_disclosure`` from declaring javascript
                        # blind to such calls.
                        # It reaches no catalogue row (``gate_named_entry`` refuses
                        # a method-kind hit with no module hint), so it is
                        # disclosure and walk coverage, not recall. A typed
                        # receiver carries ``receiver_type_hint`` (the type as
                        # the analyzer knows it) for the shared pass, which
                        # finds the type through this file's imports (ADR-0064).
                        # ``this`` outside every class lands here too.
                        if not edge_added and obj_node is not None:
                            edges.append(make_unresolved_edge(
                                lang, current_function.id, method_name,
                                node.start_point[0] + 1 + line_offset,
                                PASS_ID, run.execution_id,
                                receiver_type_hint=(
                                    var_types.get(obj_name) if obj_name else None
                                ),
                                call_construct="method",
                                stdlib_member_name=(
                                    method_name in JS_BUILTIN_METHODS
                                    # ``JSON.stringify()``: the language's own object.
                                    or (obj_name in JS_BUILTIN_NAMES
                                        and binder.bind(obj_node, obj_name) is None)
                                ),
                            ))
                            edge_added = True

            # Callback argument references: func(handler) or app.get("/path", handler)
            # When a bare identifier in the arguments resolves to a function,
            # create a references edge. Common with Express route handlers,
            # Array.forEach/map callbacks, and event listener patterns.
            if args_node is not None:
                current_function = _get_enclosing_function(
                    node, source, file_path, global_symbols,
                    symbol_by_position, line_offset, around=ancestors(node),
                ) or module_symbol
                if current_function is not None:
                    for arg in args_node.children:
                        if arg.type != "identifier":
                            continue
                        arg_name = _node_text(arg, source)
                        # WI-sofuh: resolved by the enclosing scopes first, so
                        # a parameter or local (``resolve`` passed to forEach
                        # inside a Promise callback) names nothing and a
                        # declaration in this file wins over another file's.
                        target = _resolve_value_ref(arg, arg_name)
                        # Every route marker (Express, JSX <Route>, router
                        # configs) is built by make_route_symbol and named
                        # "{METHOD} {path}", which is never a valid identifier,
                        # so an identifier lookup in global_symbols cannot
                        # return one and no route-marker disambiguation is
                        # needed here (WI-zugob).
                        if (
                            target is not None
                            and target.kind in ("function", "method", "route")
                            and target.id != current_function.id
                        ):
                            # Cross-package guard: callback args that resolve
                            # to a different npm package without an explicit
                            # import are likely false positives (e.g., error()
                            # in client-admin resolving as a callback ref from
                            # server code that passes error as argument).
                            if _is_cross_package(file_path, target.path):
                                continue
                            # Avoid duplicate: skip if we already created a
                            # direct call edge to the same target (the callee
                            # identifier itself is also an argument child).
                            if func_node is not None and _node_text(func_node, source) == arg_name:  # pragma: no cover - dedup with direct call
                                continue
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=target.id,
                                edge_type="references",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="callback_argument_reference",
                            ))
                    # Companion references edge for inline anonymous callbacks
                    # (see helper; WI-zavad).
                    _emit_anon_callback_reference_edges(
                        node, args_node, current_function, symbol_by_position,
                        file_path, line_offset, run, edges,
                    )
                if registration_contexts is not None:
                    _record_registrations(node, args_node, _edges_before_call)

            # Middleware chain edges: for Express-style route registrations
            # with multiple middleware/handler arguments, create edges between
            # consecutive handlers so the execution pipeline is visible in
            # forward/reverse slices.
            # Example: app.post('/path', auth, validate, handler) creates
            #   auth→validate and validate→handler edges.
            if args_node is not None:
                http_method, route_path = _detect_route_call(node, source)
                if http_method is not None:
                    # Collect middleware/handler arguments (skip path string, parens, commas)
                    chain_symbols: list[Symbol] = []
                    for arg in args_node.children:
                        if arg.type in ("(", ")", ",", "string", "template_string"):
                            continue
                        resolved: Symbol | None = None
                        if arg.type == "identifier":
                            arg_name = _node_text(arg, source)
                            # No route-marker disambiguation, for the same
                            # reason as above — "{METHOD} {path}" cannot
                            # collide with an identifier (WI-zugob).
                            resolved = global_symbols.get(arg_name)
                        elif arg.type == "call_expression":
                            # Factory call like need('txt') — resolve the
                            # factory function itself.
                            for child in arg.children:
                                if child.type == "identifier":
                                    fn_name = _node_text(child, source)
                                    resolved = global_symbols.get(fn_name)
                                    break
                        if resolved is not None and resolved.kind in ("function", "method", "route"):
                            # Cross-package guard: middleware chain symbols
                            # should come from the same package as the
                            # route registration file.
                            if not _is_cross_package(file_path, resolved.path):
                                chain_symbols.append(resolved)
                    # Create edges between consecutive chain entries
                    for i in range(len(chain_symbols) - 1):
                        src_sym = chain_symbols[i]
                        dst_sym = chain_symbols[i + 1]
                        if src_sym.id != dst_sym.id:
                            edges.append(Edge.create(
                                src=src_sym.id,
                                dst=dst_sym.id,
                                edge_type="references",
                                line=node.start_point[0] + 1 + line_offset,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="ast_call_direct",
                                meta={"framework_dispatch": "middleware_chain"},
                            ))

            # WI-nolut: fs.open / openSync / fs.promises.open are dual
            # fs_read + fs_write and settled by the FLAGS string at positional
            # 1; the one shared producer reads it off the parse tree, keyed on
            # this call node, over the edges the branch above emitted for it.
            stamp_io_mode_from_call(
                edges, _edges_before_call, node, source, lang,
            )
            _stamp_listener_event_crossing(edges, _edges_before_call, node, source)
            _stamp_callee_token(edges, _edges_before_call, func_node, source, line_offset)

        # new ClassName() or new namespace.ClassName()
        elif node.type == "new_expression":
            current_function = _get_enclosing_function(node, source, file_path, global_symbols, symbol_by_position, line_offset, around=ancestors(node)) or module_symbol
            class_name = None
            target_sym = None
            _by = None
            lookup_confidence = 1.0  # Default for exact match
            ns_import_path: str | None = None  # Path hint for namespace imports
            ns_alias: str | None = None
            # Whether the constructed name is one this file binds (a class, a
            # variable, a parameter, an import): then it is not the global.
            _name_is_bound = False
            # ``new Intl.Collator()``, ``new window.WebSocket()``: the name the
            # construction is written THROUGH, when the file binds it to
            # nothing (so it is a global, not a local, an import or a
            # parameter). The constructed name is then that global's member
            # and is looked up as nothing else.
            _through_global: str | None = None

            for child in node.children:
                if child.type == "identifier":
                    # new ClassName()
                    class_name = _node_text(child, source)
                    # A class this call site sees in scope is the one meant.
                    _seen = binder.bind(child, class_name)
                    _name_is_bound = _seen is not None
                    if (
                        _seen is not None and _seen[0] == _BOUND_SYMBOL
                        and _seen[1] is not None and _seen[1].kind == "class"
                    ):
                        target_sym, _by = _seen[1], resolved_by.LEXICAL_SCOPE
                    break
                elif child.type == "member_expression":
                    # new namespace.ClassName()
                    ns_name = None
                    cls_name = None
                    for mc in child.children:
                        if mc.type == "identifier":
                            ns_name = _node_text(mc, source)
                        elif mc.type == "property_identifier":
                            cls_name = _node_text(mc, source)
                    if ns_name and ns_name in namespace_imports and cls_name:
                        class_name = cls_name
                        # Track import path for disambiguation
                        ns_import_path = namespace_imports[ns_name]
                        ns_alias = ns_name
                    elif ns_name and cls_name:
                        _object = child.child_by_field_name("object")
                        if (
                            _object is not None and _object.type == "identifier"
                            and binder.bind(_object, ns_name) is None
                        ):
                            class_name, _through_global = cls_name, ns_name
                    break

            # An import names a FILE (the table, ``_import_scopes``): of
            # several same-named classes the instantiation is the one that
            # file declares: ``new ns.Client()`` under a namespace binding,
            # ``new Client()`` under a named import, a destructured require
            # (``import { Client as C }`` looks up the original name) or a
            # default import. The shared pass reads no ``instantiates`` stub
            # (ADR-0064's known gap), so the analyzer follows the import here.
            if class_name and target_sym is None and _through_global is None:
                if ns_alias is not None:
                    _module, _declared = scope.namespace(ns_alias), class_name
                else:
                    _bound = scope.named(class_name)
                    _module, _declared = (
                        (_bound.module, _bound.name) if _bound is not None else (None, "")
                    )
                # A file that passes the name on (a barrel ``index.ts``) is
                # followed to the one that declares it, by the shared rule.
                _classes = [
                    s
                    for _f, _n in (
                        declaring_files(_module, _declared, _declares_class, import_scopes or {})
                        if _module is not None else ()
                    )
                    for s in (symbols_by_name or {}).get(_n, ())
                    if s.kind == "class" and s.path == (files_by_rel or {}).get(_f)
                ]
                if len(_classes) == 1:
                    target_sym = _classes[0]
                    _by = resolved_by.IMPORT
            # Otherwise resolve via class_resolver, using the import path as a hint
            if class_name and target_sym is None and _through_global is None:
                lookup_result = class_resolver.lookup(class_name, path_hint=ns_import_path)
                if lookup_result.found and lookup_result.symbol is not None:
                    target_sym = lookup_result.symbol
                    lookup_confidence = lookup_result.confidence
                    _by = lookup_result.resolved_by

            # Emit instantiates edge
            if current_function and target_sym:
                edge = Edge.create(
                    src=current_function.id,
                    dst=target_sym.id,
                    edge_type="instantiates",
                    line=node.start_point[0] + 1 + line_offset,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_new",
                    resolution_score=lookup_confidence,
                    resolved_by=_by,
                )
                edges.append(edge)
            elif current_function and class_name:
                # No class of the run is what is constructed: a library's
                # (``new Client()`` of ``pg``), a global (``new Map()``), or a
                # declaration the analyzer does not see as a class. The
                # construction is still one, and is reported as the stub a
                # call to such a name gets, under the module the import names.
                # The name the module exports, not a local alias
                # (``import { Pool as P }``; ``new P()`` constructs ``Pool``).
                _from = (
                    ns_import_path if ns_alias is not None
                    # A member of a global is no import, whatever the file
                    # imports under the member's name.
                    else None if _through_global is not None
                    else (named_imports or {}).get(class_name)
                )
                _stub_name = (
                    class_name if ns_alias is not None or not _from
                    else (named_import_originals or {}).get(class_name, class_name)
                )
                _stub = make_unresolved_edge(
                    lang, current_function.id, _stub_name,
                    node.start_point[0] + 1 + line_offset,
                    PASS_ID, run.execution_id,
                    module_hint=(
                        _normalize_import_module_hint(_from) if _from
                        # A global whose construction a row names is its own
                        # module (``JS_KNOWN_GLOBAL_CONSTRUCTIONS``), unless
                        # the file binds the name to something of its own.
                        # Through the global object the member is the global
                        # itself (``new window.Date()``), whatever the file
                        # binds under that name; through any other global it
                        # is that namespace's (``Intl.Collator``).
                        else f"{_through_global}.{class_name}"
                        if _through_global is not None
                        and _through_global not in JS_GLOBAL_OBJECTS
                        and f"{_through_global}.{class_name}" in JS_KNOWN_GLOBAL_CONSTRUCTIONS
                        else class_name
                        if ns_alias is None
                        and (_through_global in JS_GLOBAL_OBJECTS
                             or (_through_global is None and not _name_is_bound))
                        and class_name in JS_KNOWN_GLOBAL_CONSTRUCTIONS
                        else "external"
                    ),
                    instantiates=True,
                    call_construct="constructor",
                    # How many arguments the construction writes: a row can
                    # depend on it (``new Date()`` reads the clock, ``new
                    # Date(ms)`` does not).
                    argument_count=_construction_argument_count(node),
                )
                # Where the constructed name is written, as a call states
                # where its callee's is: a backend's index says what that
                # token names. Only when the token spells the stub's name
                # (``new P()`` of ``import { Pool as P }`` constructs
                # ``Pool``, which the token ``P`` does not spell).
                _token = _constructed_name_token(node)
                if _token is not None and _node_text(_token, source) == _stub_name:
                    _stub.meta = {**(_stub.meta or {}), "callee_token": [
                        _token.start_point[0] + 1 + line_offset, _token.start_point[1]]}
                edges.append(_stub)

            # Companion references edge (WI-zavad) for an
            # inline anonymous callback passed to a constructor — the canonical
            # ``new Promise((res, rej) => {})`` / ``new Observable(cb)`` form.
            _emit_anon_callback_reference_edges(
                node, node.child_by_field_name("arguments"), current_function,
                symbol_by_position, file_path, line_offset, run, edges,
            )

            # Track variable type for type inference
            # Check if this new_expression is part of a variable assignment.
            # A member of a namespace global (``new Intl.Collator()``) is not
            # tracked: its bare name could be a class of the repository's.
            if class_name and node.parent and (
                _through_global is None or _through_global in JS_GLOBAL_OBJECTS
            ):
                parent = node.parent
                if (
                    parent.type == "variable_declarator"
                    and parent.child_by_field_name("type") is None
                ):
                    # Find variable name
                    for pc in parent.children:
                        if pc.type == "identifier":
                            var_name = _node_text(pc, source)
                            # The type as written: ``new ns.K()`` through a
                            # namespace binding of a repository file is
                            # ``ns.K``, which the shared pass reads through
                            # the table (ADR-0064); a library's keeps the
                            # bare name the catalogue routes key on.
                            var_types[var_name] = (
                                f"{ns_alias}.{class_name}"
                                if ns_alias is not None and scope.namespace(ns_alias) is not None
                                else class_name
                            )
                            # INV-misup: a namespace-constructed class keeps
                            # its module (``new net.Socket()`` -> ``net.Socket``)
                            # so the call site can name the row the catalogue
                            # keys; a bare global constructor keys on itself.
                            _constructed: str | None = _constructed_module(
                                class_name, ns_import_path,
                            )
                            if _constructed is not None:
                                var_ctor_modules[var_name] = _constructed
                            else:
                                var_ctor_modules.pop(var_name, None)
                            break

        # Handler REGISTRATION by property assignment (WI-dosuh).
        #
        # ``ws.onmessage = h`` is the browser receive surface short of
        # ``addEventListener``, and it is not a call, so the member-call
        # cascade above -- every branch of which keys on a
        # ``call_expression`` -- cannot see it. This branch is what makes the
        # catalogue rows ``WebSocket.onmessage``, ``WebSocket.onclose`` and
        # ``EventSource.onmessage`` reachable.
        #
        # ``augmented_assignment_expression`` covers ``||=`` and ``??=``,
        # which register a handler by the same mechanism under a different
        # operator; leaving them out would be a blind spot needing its own
        # disclosure.
        #
        # THE VALUE IS NOT READ. A registration is a registration whether the
        # handler is a name, a function expression or an arrow, and the row is
        # chosen by the receiver and the property. ``ws.onmessage = null``
        # (deregistration) therefore emits too: it names the same boundary,
        # and it cannot become a finding, because the taint walk enters a
        # handler through the handler symbol and ``null`` has none.
        #
        # This edge only classifies the boundary; taint must also ENTER the
        # handler. It does so through the ``references`` edge emitted below
        # for a named handler, which the taint walk crosses as a callback
        # registration (``edge_types.is_callback_registration``; WI-nisud)
        # even though ``references`` is not in ``TAINT_CALL_EDGE_TYPES``.
        elif node.type in (
            "assignment_expression", "augmented_assignment_expression",
        ):
            _registered = False
            _lhs = node.child_by_field_name("left")
            _prop_node = (
                _lhs.child_by_field_name("property")
                if _lhs is not None and _lhs.type == "member_expression"
                else None
            )
            if (
                _lhs is not None
                and _prop_node is not None
                and _prop_node.type == "property_identifier"
            ):
                _obj_node = _lhs.child_by_field_name("object")
                _prop_name = _node_text(_prop_node, source)
                _recv_module: str | None = None
                _recv_hint: str | None = None
                if _obj_node is not None and _obj_node.type == "identifier":
                    # Resolved by the SAME helper the call cascade uses, so a
                    # receiver that types for ``ws.send(x)`` types for
                    # ``ws.onmessage = h`` on the next line.
                    _recv_name = _node_text(_obj_node, source)
                    _recv_module = _named_receiver_module(
                        _recv_name, var_types, var_ctor_modules,
                    )
                    _recv_hint = var_types.get(_recv_name)
                elif _obj_node is not None and _obj_node.type == "new_expression":
                    # ``new WebSocket(u).onmessage = h`` -- the receiver IS the
                    # construction, as in the inline member-call form.
                    _recv_module = _new_expression_module(
                        _obj_node, source, namespace_imports,
                    )
                # THE PROPERTY MUST BE ONE THE CATALOGUE ROWS. Emitting for
                # every property write would put ``ws.binaryType = 'blob'``
                # in the graph as a ``calls`` edge, asserting a call that
                # never happens; the catalogue-derived set makes the emitted
                # set the matchable set.
                if _recv_module is not None and _prop_name in JS_ASSIGNABLE_ROWS.get(
                    _recv_module, frozenset(),
                ):
                    current_function = _get_enclosing_function(
                        node, source, file_path, global_symbols,
                        symbol_by_position, line_offset, around=ancestors(node),
                    ) or module_symbol
                    if current_function is not None:
                        edges.append(make_unresolved_edge(
                            lang, current_function.id, _prop_name,
                            node.start_point[0] + 1 + line_offset,
                            PASS_ID, run.execution_id,
                            module_hint=_recv_module,
                            receiver_type_hint=_recv_hint,
                            call_construct="assignment",
                        ))
                        _registered = True

            # The FUNCTION handed over by a property write (WI-vubal). The row
            # edge above names the boundary, not the handler; this edge names
            # the handler, so a forward slice from ``setup`` reaches ``handle``
            # and a reverse slice from ``handle`` finds who registered it.
            # This is the third spelling of a relationship js_ts already
            # records for an object-literal value and a callback argument.
            #
            # THE EVIDENCE TYPE IS THE TAINT DECISION
            # (``edge_types.is_callback_registration``). A write the branch
            # above classified as a catalogued handler registration is the
            # same act as ``ws.addEventListener('message', handle)`` and
            # carries that stamp, so the walk enters ``handle``. Every other
            # write (``obj.h = fn``, ``module.exports = fn``) carries the
            # object-literal stamp, which is deliberately NOT crossable:
            # ``module.exports = parse`` must not flow a module-level source
            # into every exported function.
            _rhs = node.child_by_field_name("right")
            if (
                _lhs is not None
                and _lhs.type in ("member_expression", "subscript_expression")
                and _rhs is not None
                and _rhs.type == "identifier"
            ):
                _handler = _resolve_value_ref(_rhs, _node_text(_rhs, source))
                if (
                    _handler is not None
                    and _handler.kind in ("function", "method")
                    and not _is_cross_package(file_path, _handler.path)
                ):
                    _registrar = _get_enclosing_function(
                        node, source, file_path, global_symbols,
                        symbol_by_position, line_offset, around=ancestors(node),
                    ) or module_symbol
                    if _registrar is not None and _registrar.id != _handler.id:
                        edges.append(Edge.create(
                            src=_registrar.id,
                            dst=_handler.id,
                            edge_type="references",
                            line=node.start_point[0] + 1 + line_offset,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type=(
                                "callback_argument_reference" if _registered
                                else "object_field_reference"
                            ),
                        ))

            # The same for a function written there (``ws.onmessage = () => {}``).
            if _lhs is not None and _assigned_member(node) is not None:
                _emit_bound_value_reference(node, "right", is_entered=_registered)

            # META-mino: ``f = handler`` -- a plain name bound to a function.
            if (
                node.type == "assignment_expression"
                and _lhs is not None
                and _lhs.type == "identifier"
                and _rhs is not None
                and _rhs.type == "identifier"
            ):
                _emit_value_reference(node, _rhs, "function_reference")

        # Object literal function references: {onClick: handleClick}
        # AST: pair → property_identifier : identifier
        # When the value is a bare identifier that resolves to a function,
        # create a references edge. Common in React, Express config, etc.
        elif node.type == "pair":
            value_node = None
            seen_colon = False
            for pair_child in node.children:
                if pair_child.type == ":":
                    seen_colon = True
                elif seen_colon and pair_child.type == "identifier":
                    value_node = pair_child
                    break
            # Cross-package guard: object field refs should not
            # cross npm package boundaries (inside the helper).
            if value_node is not None:
                _emit_value_reference(node, value_node, "object_field_reference")
            else:
                _emit_bound_value_reference(node)

        # Shorthand property: {handleClick} — equivalent to {handleClick: handleClick}
        elif node.type == "shorthand_property_identifier":
            _emit_value_reference(node, node, "object_field_reference")

        # META-mino: a function VALUE stored in a declaration or an array --
        # ``const f = handler`` (module level or local), ``[a, b]`` (a
        # dispatch table). The plain-assignment twin, ``f = handler``, is in
        # the assignment arm above. Not a callback registration, so taint does
        # not walk it: storing a function is not calling it.
        elif node.type == "variable_declarator":
            # ``const x: T = ...``: the type the declaration writes is the
            # local's type, whatever the value (``new`` and a declared return
            # type below type only an unannotated declarator).
            _declared = _annotation_type(node.child_by_field_name("type"), source)
            _declared_name = node.child_by_field_name("name")
            if _declared is not None and _declared_name is not None and _declared_name.type == "identifier":
                var_types[_node_text(_declared_name, source)] = _declared
            value_node = node.child_by_field_name("value")
            if value_node is not None and value_node.type == "identifier":
                _emit_value_reference(node, value_node, "function_reference")
        elif node.type == "array":
            for element in node.named_children:
                if element.type == "identifier":
                    _emit_value_reference(node, element, "function_reference")

    return edges


def _extract_symbols_and_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    lang: str,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge]]:
    """Extract symbols and edges from a parsed tree (legacy single-file).

    For single-file analysis; for cross-file resolution, use
    analyze_javascript.
    """
    symbols = _extract_symbols(tree, source, file_path, lang, run)
    populate_docstrings_from_tree(tree.root_node, source, symbols)

    # Build local symbol registry
    global_symbols: dict[str, Symbol] = {}
    global_classes: dict[str, Symbol] = {}

    for sym in symbols:
        global_symbols[sym.name] = sym
        if sym.kind == "class":
            global_classes[sym.name] = sym

    # INV-kokaj: find the file pseudo-node (kind="file") for top-level
    # call attribution. Filtered by language because non-JS/TS file
    # Symbols may appear in this list when called from polyglot wrappers.
    mod_sym = next(
        (s for s in symbols if s.kind == "file" and s.language == lang),
        None,
    )
    edges = _extract_edges(tree, source, file_path, lang, run, global_symbols, global_classes,
                           module_symbol=mod_sym)
    return symbols, edges


def _get_parser_for_lang(
    is_typescript: bool, tsx: bool = False,
) -> Optional["tree_sitter.Parser"]:
    """Get tree-sitter parser for TypeScript or JavaScript.

    ``tsx`` selects the TSX variant of the TypeScript grammar (a ``<script
    lang="tsx">`` block), which reads JSX that the plain TypeScript grammar
    parses as broken type assertions.
    """
    try:
        import tree_sitter
        import tree_sitter_javascript
    except ImportError:
        return None

    parser = tree_sitter.Parser()

    if is_typescript:
        try:
            import tree_sitter_typescript

            lang_ptr = (
                tree_sitter_typescript.language_tsx() if tsx
                else tree_sitter_typescript.language_typescript()
            )
            parser.language = tree_sitter.Language(lang_ptr)
            return parser
        except ImportError:
            # Fall back to JavaScript parser
            parser.language = tree_sitter.Language(tree_sitter_javascript.language())
            return parser
    else:
        parser.language = tree_sitter.Language(tree_sitter_javascript.language())
        return parser


def _rel_or_abs(path: Path, repo_root: Path) -> str:
    """``path`` relative to ``repo_root``, or as given when it is not under it."""
    try:
        return str(path.relative_to(repo_root))
    except ValueError:  # pragma: no cover - defensive: every analysed file is under the root
        return str(path)


def _parse_js_ts_file(
    file_path: Path, parser: "tree_sitter.Parser", source: bytes, run: AnalysisRun,
    repo_root: Path,
) -> tuple["_ParsedFile", list[Symbol]]:
    """Pass 1 of one JavaScript/TypeScript file: its parse with the import
    facts Pass 2 reads, and its symbols. Nothing is added to the run's
    collections here, so a file that raises adds nothing."""
    tree = parser.parse(source)
    record_partial_parse(run, str(file_path.relative_to(repo_root)), tree)  # WI-bulaz
    lang = _get_language_for_file(file_path)
    # One walk serves every filtered pass of this file (``_NodeIndex``).
    nodes = _NodeIndex(tree.root_node, (
        _IMPORT_STATEMENTS, _VARIABLE_DECLARATORS, _VARIABLE_DECLARATIONS,
        _TS_TYPE_DECLARATION_NODES,
    ))
    module_objects: set[str] = set()
    ns_imports = _extract_namespace_imports(tree, source, module_objects, nodes)
    nm_imports, nm_originals = _extract_named_imports(tree, source, nodes)
    parsed = _ParsedFile(
        path=file_path, tree=None, source=source, lang=lang,
        namespace_imports=ns_imports, named_imports=nm_imports,
        named_import_originals=nm_originals,
        default_export=_default_export_name(tree, source),
        module_objects=frozenset(module_objects),
        require_bindings=_require_bindings(tree, source, nodes),
        **_tree_records(tree, source),
    )
    symbols = _extract_symbols(
        tree, source, file_path, lang, run, repo_root=repo_root, nodes=nodes,
    )
    del nodes
    populate_docstrings_from_tree(tree.root_node, source, symbols)
    return parsed, symbols


def _parse_sfc_blocks(
    file_path: Path,
    blocks: list[SfcScriptBlock],
    run: AnalysisRun,
    repo_root: Optional[Path] = None,
) -> tuple[list[_ParsedFile], list[Symbol]]:
    """Parse a single-file component's ``<script>`` blocks (pass 1).

    Returns one ``_ParsedFile`` per parsed block (each keeps its own grammar,
    language and line offset, so pass 2 walks each block on its own) and the
    file's symbols, among which there is exactly ONE ``kind="file"`` symbol
    (WI-rolub). ``_extract_symbols`` mints the file pseudo-node for every tree
    it is given, so extracting each block independently would make ``<script
    lang="ts">`` plus ``<script setup lang="ts">`` two symbols with one id,
    and a JavaScript ``context="module"`` block beside a TypeScript instance
    block a ``javascript:`` and a ``typescript:`` file node for one file.

    The file symbol's language is the component's own (``taxonomy.get_language``
    of the path: ``vue``, ``svelte``), the slot the component analyzers anchor
    on and the one ``file_records`` keeps, so a component no template edge
    names still has its file node there and its members fold that node's
    stable id (WI-vavag); every block is extracted with that ``file_lang`` so
    all blocks' copies of the pseudo-node share its id, the first copy is
    kept, and its span is widened to cover every block. Members keep their
    own block's language.
    """
    file_lang = get_language(file_path) or (
        "typescript" if any(b.is_typescript for b in blocks) else "javascript"
    )
    parsed: list[_ParsedFile] = []
    symbols: list[Symbol] = []
    file_symbol: Optional[Symbol] = None
    for block in blocks:
        parser = _get_parser_for_lang(block.is_typescript, tsx=block.is_tsx)
        if parser is None:
            continue
        source_bytes = block.content.encode("utf-8")
        tree = parser.parse(source_bytes)
        lang = "typescript" if block.is_typescript else "javascript"
        line_offset = block.start_line - 1
        component_objects: set[str] = set()
        ns_imports = _extract_namespace_imports(tree, source_bytes, component_objects)
        nm_imports, nm_originals = _extract_named_imports(tree, source_bytes)
        parsed.append(_ParsedFile(
            path=file_path, tree=None, source=source_bytes,
            lang=lang, line_offset=line_offset, namespace_imports=ns_imports,
            named_imports=nm_imports,
            named_import_originals=nm_originals,
            require_bindings=_require_bindings(tree, source_bytes),
            component_module_objects=frozenset(component_objects),
            grammar=(block.is_typescript, block.is_tsx),
            **_tree_records(tree, source_bytes),
        ))
        block_symbols = _extract_symbols(
            tree, source_bytes, file_path, lang, run, line_offset,
            repo_root=repo_root, file_lang=file_lang,
        )
        populate_docstrings_from_tree(tree.root_node, source_bytes, block_symbols)
        for sym in block_symbols:
            if sym.kind != "file":
                symbols.append(sym)
            elif file_symbol is None:
                file_symbol = sym
            else:
                # Same id by construction; keep the first and cover this block.
                assert file_symbol.span is not None and sym.span is not None
                file_symbol.span = Span(
                    start_line=min(file_symbol.span.start_line, sym.span.start_line),
                    end_line=max(file_symbol.span.end_line, sym.span.end_line),
                    start_col=0,
                    end_col=0,
                )
                file_symbol.line_span = (
                    file_symbol.span.end_line - file_symbol.span.start_line + 1
                )
    if file_symbol is not None:
        symbols.insert(0, file_symbol)
    return parsed, symbols


def _analyze_sfc_file(
    file_path: Path,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge], bool]:
    """Analyze one Svelte / Vue file on its own (legacy single-file path).

    Pass 1 is :func:`_parse_sfc_blocks`, so the file has one file symbol;
    pass 2 resolves every block against the whole file's symbols (a ``<script
    setup>`` call to a function of the plain ``<script>`` resolves) and
    anchors file-level edges on that one file symbol.

    Returns (symbols, edges, success).
    """
    try:
        source_text = file_path.read_text(encoding="utf-8", errors="replace")
    except (OSError, IOError):
        return [], [], False

    parsed, symbols = _parse_sfc_blocks(
        file_path, _extract_sfc_scripts(source_text), run,
    )
    local_symbols: dict[str, Symbol] = {}
    local_classes: dict[str, Symbol] = {}
    for sym in symbols:
        local_symbols[sym.name] = sym
        if sym.kind == "class":
            local_classes[sym.name] = sym
    file_symbol = next((s for s in symbols if s.kind == "file"), None)

    edges: list[Edge] = []
    for pf in parsed:
        edges.extend(_extract_edges(
            pf.parse(), pf.source, pf.path, pf.lang, run,
            local_symbols, local_classes, pf.line_offset,
            module_symbol=file_symbol,
        ))
    return symbols, edges, True


def _analyze_svelte_file(
    file_path: Path,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge], bool]:
    """Analyze a Svelte file by extracting and parsing <script> blocks.

    Returns (symbols, edges, success).
    """
    return _analyze_sfc_file(file_path, run)


def _analyze_vue_file(
    file_path: Path,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge], bool]:
    """Analyze a Vue SFC file by extracting and parsing <script> blocks.

    Returns (symbols, edges, success).
    """
    return _analyze_sfc_file(file_path, run)


# Two relations with other producers, both declared (ADR-0057 §10).
#
# With the ``scip_typescript`` backend this analyzer is the INCUMBENT for
# ``javascript`` and ``typescript``: the two emit a record each for one
# declaration, and the anchor says how they pair. ``Symbol.name`` here is
# qualified by the owner (``Shape.area``), so the declaration's own name is
# the last segment, and ``Symbol.span`` is the whole item.
#
# With the component analyzers it shares ``vue`` and ``svelte`` but never a
# record: it reads a component file's <script> block (functions, classes,
# variables), they read its template (slots, events, blocks, directives).
# That is declared on THEIR registrations (``MergeDisjoint`` naming this
# analyzer), which is enough for the pair: a registration carries one
# relation, and this one's is the anchor. Declared, not inferred: a rule
# keyed on "two backends for one language" would misfire on exactly that
# pair. ``test_registry_merge_contract`` runs both sides on a component and
# pins that the record sets are disjoint.
@register_analyzer(
    "javascript",
    supports_max_files=True,
    languages=["javascript", "typescript", "vue", "svelte"],
    merge=MergeAnchor(
        name_key=last_segment(QUALIFIED_NAME_SEPARATORS["javascript"]),
        span_role=SPAN_ROLE_ITEM,
        # Nothing to declare: every tracked attribute's default is absent,
        # so each record says for itself whether this producer observed it.
        observes=(),
    ),
)
def analyze_javascript(
    repo_root: Path, max_files: int | None = None
) -> JsAnalysisResult:
    """Analyze all JavaScript/TypeScript/Svelte/Vue files in a repository.

    Runs three passes (see the module docstring's How It Works):
    1. Parse all files and extract symbols into global registry
    2. Detect calls; bind those the file's own evidence settles and emit the
       rest with facts for the shared pass
    3. Build framework UsageContexts from each file's AST

    Returns a JsAnalysisResult with symbols, edges, and provenance.
    If tree-sitter is not available, returns empty result with skip info.

    Args:
        repo_root: Root directory of the repository
        max_files: Optional limit on number of files to analyze
    """
    return _jsts_analyzer.analyze(repo_root, max_files=max_files)


def _analyze_javascript_impl(
    repo_root: Path, max_files: int | None = None
) -> JsAnalysisResult:
    """Internal implementation of JS/TS analysis.

    Called by JstsTreeSitterAnalyzer.analyze(); it checks grammar
    availability itself (``_check_grammar_available``) and returns a
    skipped result when the grammar is missing.
    """
    start_time = time.time()

    # Create analysis run for provenance
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Check for tree-sitter availability
    if not _jsts_analyzer._check_grammar_available():
        skip_reason = "javascript analysis skipped: grammar not available. " \
                      "Install the required tree-sitter grammar package."
        warnings.warn(skip_reason, UserWarning, stacklevel=3)
        run.duration_ms = int((time.time() - start_time) * 1000)
        return JsAnalysisResult(
            run=run,
            skipped=True,
            skip_reason="javascript tree-sitter grammar not available",
            skip_reason_code=DEPENDENCY_UNAVAILABLE,
        )

    # Pass 1: Parse all files and extract symbols
    parsed_files: list[_ParsedFile] = []
    all_symbols: list[Symbol] = []
    files_analyzed = 0
    files_skipped = 0

    # Analyze JS/TS files
    js_ts_files = list(find_js_ts_files(repo_root, max_files=max_files))
    stage_begin("pass 1/3 parse", js_ts_files)
    def symbols_of(file_path: Path) -> tuple[_ParsedFile, list[Symbol]] | None:
        """Pass 1 of one file; ``None`` for a file that is skipped."""
        parser = _get_parser_for_file(file_path)
        if parser is None:
            return None
        try:
            source = file_path.read_bytes()
        except (OSError, IOError) as e:  # pragma: no cover - IO errors hard to trigger in tests
            run.record_failed_file(str(file_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")
            return None
        # Skip binary files: .ts extension is ambiguous between TypeScript
        # and MPEG Transport Stream.  Null bytes in the first 8 KB indicate
        # binary content (same heuristic git uses).
        if b"\x00" in source[:8192]:
            return None
        # A file that raises is skipped whole: its parsed file and its symbols
        # are added together, after both are made (``skipping_failed_file``).
        found: tuple[_ParsedFile, list[Symbol]] | None = None
        with skipping_failed_file(run, str(file_path.relative_to(repo_root)), "symbols"):
            found = _parse_js_ts_file(file_path, parser, source, run, repo_root)
        return found

    # Each file's Pass 1 reads only the file, so forked workers may share the
    # files out (``files_in_workers``); they are taken here in file order.
    symbol_outcomes = files_in_workers(js_ts_files, symbols_of, run)
    for index, file_path in enumerate(js_ts_files):
        count_step(file_path, -1)
        found = file_outcome(symbol_outcomes, index, file_path, symbols_of, run)
        if found is None:
            files_skipped += 1
            continue
        parsed, symbols = found
        parsed_files.append(parsed)
        all_symbols.extend(symbols)
        files_analyzed += 1

    # Analyze Svelte and Vue single-file components: one extractor and one
    # pass-1 helper serve both hosts, and each file yields one file symbol
    # however many <script> blocks it has (WI-rolub).
    for find_sfc_files in (find_svelte_files, find_vue_files):
        for file_path in find_sfc_files(repo_root, max_files=max_files):
            try:
                source_text = file_path.read_text(encoding="utf-8", errors="replace")
            except (OSError, IOError) as e:  # pragma: no cover - IO errors hard to trigger in tests
                files_skipped += 1
                run.record_failed_file(str(file_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")
                continue
            with skipping_failed_file(run, str(file_path.relative_to(repo_root)), "symbols") as failure:
                sfc_parsed, sfc_symbols = _parse_sfc_blocks(
                    file_path, _extract_sfc_scripts(source_text), run,
                    repo_root=repo_root,
                )
                parsed_files.extend(sfc_parsed)
                all_symbols.extend(sfc_symbols)
            if failure.failed:
                files_skipped += 1
                continue
            files_analyzed += 1

    # Build global symbol registries
    global_symbols: dict[str, Symbol] = {}
    global_classes: dict[str, Symbol] = {}
    # All symbols indexed by name (supports multiple with same name for disambiguation)
    # INV-fafol: path -> that file's symbols, built once. Symbols carry a
    # repo-relative ``path`` and ``pf_name`` is computed the same way, so the
    # keys agree; a mismatch would yield an empty list and silently make the
    # anchoring inert.
    _symbols_by_path = symbols_by_path_index(all_symbols)
    symbols_by_name: dict[str, list[Symbol]] = {}
    # Position-based lookup for inline route handlers: (file_path, start_line, start_col) -> Symbol
    symbol_by_position: dict[tuple[str, int, int], Symbol] = {}

    for sym in all_symbols:
        global_symbols[sym.name] = sym
        # Multi-value index for import-path disambiguation
        if sym.name not in symbols_by_name:
            symbols_by_name[sym.name] = []
        symbols_by_name[sym.name].append(sym)
        # Index by position for inline handler lookup in UsageContext creation.
        # A symbol without a span has no position to index; consumers fall
        # back to name-based lookup in global_symbols.
        if sym.span is not None:
            symbol_by_position[(sym.path, sym.span.start_line, sym.span.start_col)] = sym
        if sym.kind == "class":
            global_classes[sym.name] = sym

    # Pass 2: Extract edges using global symbol registry
    resolver = NameResolver(global_symbols)
    class_resolver = NameResolver(global_classes)
    stage_end()  # what lies between the passes is not counted, and its line says so
    import_scopes, files_by_rel = _import_scopes(
        parsed_files, repo_root, _declared_callables(all_symbols, repo_root),
    )
    package_index = _JsPackageIndex([pf.path for pf in parsed_files])
    all_edges: list[Edge] = []
    # Registration usage contexts, recorded while the edges are resolved
    # (the handler is found the way its references edge is; WI-movur).
    registration_contexts: list[UsageContext] = []
    source_bytes = sum(len(pf.source) for pf in parsed_files)
    stage_begin("pass 2/3 edges", total=len(parsed_files), bytes_total=source_bytes)
    def edges_of(pf: _ParsedFile) -> tuple[list[Edge], list[UsageContext]] | None:
        # A file whose edges raise loses them and its registration contexts
        # (gathered per file, added with its edges); its symbols stay.
        found: tuple[list[Edge], list[UsageContext]] | None = None
        with skipping_failed_file(run, _rel_or_abs(pf.path, repo_root), "edges"):
            tree = pf.parse()  # the file's tree for this pass only (_ParsedFile)
            file_registrations: list[UsageContext] = []
            # Look up the file pseudo-node by its canonical name (the
            # repo-relative path the Pass 1 emitter stamped; INV-kokaj). Fall
            # back to absolute path for repo_root-less callers.
            try:
                pf_name = str(pf.path.relative_to(repo_root))
            except ValueError:  # pragma: no cover - defensive
                pf_name = str(pf.path)
            file_mod_sym = global_symbols.get(pf_name)
            edges = _extract_edges(
                tree, pf.source, pf.path, pf.lang, run,
                global_symbols, global_classes, pf.line_offset,
                pf.namespace_imports or {},
                resolver, class_resolver,
                symbol_by_position,
                pf.named_imports or {},
                symbols_by_name,
                module_symbol=file_mod_sym,
                named_import_originals=pf.named_import_originals or {},
                file_symbols=symbols_for_path(_symbols_by_path, str(pf.path), pf_name),
                module_objects=pf.module_objects,
                import_scope=import_scopes[pf_name],
                files_by_rel=files_by_rel,
                import_scopes=import_scopes,
                package_index=package_index,
                registration_contexts=file_registrations,
            )
            # Emit module_attr_ref edges for attribute reads on imported modules
            # and well-known JS/Node globals (``process``, ``window``,
            # ``document``, ``navigator``; WI-lozug).  Pairs with the
            # ``attributes:`` entries in io_primitives/javascript.yaml —
            # without this emission, env_read / ipc_send / ipc_recv chains
            # that target ``process.env`` / ``process.stdout`` / etc. would be
            # silently inert.  The src is the innermost callable containing the
            # read (``enclosing_symbols`` below, INV-fafol); a read outside any
            # callable falls back to the file pseudo-symbol ``file_mod_sym``
            # registered by Pass 1.
            # The binding's module in the CALL path's spelling, scheme dropped
            # (``node:path`` -> ``path``; WI-fiham), so a read and a call through
            # one require name one module. Relative leaders are kept (INV-juvul).
            combined_imports = {
                **{name: _strip_import_scheme(module) for name, module in {
                    **(pf.namespace_imports or {}),
                    **(pf.named_imports or {}),
                }.items()},
                "process": "process",
                "window": "window",
                "document": "document",
                "navigator": "navigator",
            }
            # file_mod_sym is registered by Pass 1 for every file in
            # parsed_files (see the INV-kokaj file pseudo-node emission in
            # ``_extract_symbols``), so it is non-None here.  A
            # defensive ``is not None`` check is omitted intentionally.
            attr_start = len(edges)
            emit_module_attribute_refs(
                tree.root_node,
                pf.source,
                combined_imports,
                file_mod_sym,
                pf.lang,
                edges,
                node_kinds=("member_expression",),
                object_field_names=("object",),
                property_field_names=("property",),
                pass_id=PASS_ID,
                run_id=run.execution_id,
                call_node_kinds=("call_expression",),
                call_function_field_names=("function",),
                call_function_wrapper_kinds=_MISPLACED_OPERATORS,
                # INV-hopib: record the call a stream is handed to.
                carrier_call_kinds=("call_expression", "new_expression"),
                # Anchor each read to the callable that performs it, not to the
                # file (INV-fafol). Propagation pairs a source and a sink that
                # share a caller, so a file-anchored source can never reach any
                # sink: a file-anchored ``process.env.API_KEY`` read would never
                # pair with an ``fs.writeFileSync`` in the function that reads it.
                enclosing_symbols=symbols_for_path(
                    _symbols_by_path, str(pf.path), pf_name,
                ),
            )
            _retarget_in_tree_module_attrs(
                edges, attr_start, pf.path, symbols_by_name, run.execution_id,
                _module_object_reads(pf, tree),
            )
            # ADR-0015 Tier 1: automatic dataflow annotation from AST context
            if _df_config is not None:
                annotate_dataflow(edges, tree, pf.source, _df_config)
            found = (edges, file_registrations)
        return found

    # Each file's Pass 2 returns its edges and registration contexts, so
    # forked workers may share the files out; they are added in file order.
    edge_outcomes = files_in_workers(parsed_files, edges_of, run)
    for index, pf in enumerate(parsed_files):
        count_step(pf.path, len(pf.source))
        edges_found = file_outcome(edge_outcomes, index, pf, edges_of, run)
        if edges_found is not None:
            all_edges.extend(edges_found[0])
            registration_contexts.extend(edges_found[1])

    # Pass 3: Extract usage contexts for call-based frameworks
    all_usage_contexts: list[UsageContext] = []
    stage_begin("pass 3/3 usages", total=len(parsed_files), bytes_total=source_bytes)
    def contexts_of(pf: _ParsedFile) -> list[UsageContext] | None:
        # A file whose extractors raise adds none of its contexts.
        found: list[UsageContext] | None = None
        with skipping_failed_file(run, _rel_or_abs(pf.path, repo_root), "usage contexts"):
            file_contexts: list[UsageContext] = []
            tree = pf.parse()  # the file's tree for this pass only (_ParsedFile)
            # One walk serves every extractor of this file (``_NodeIndex``).
            nodes = _NodeIndex(tree.root_node, _USAGE_CONTEXT_GROUPS)
            # Express-style route calls (app.get, router.post, etc.)
            usage_contexts = _extract_express_usage_contexts(
                tree, pf.source, pf.path, global_symbols, pf.line_offset,
                symbol_by_position, nodes,
            )
            file_contexts.extend(usage_contexts)

            # Hapi config-object route calls (server.route({ method, path, handler }))
            hapi_contexts = _extract_hapi_usage_contexts(
                tree, pf.source, pf.path, global_symbols, pf.line_offset, nodes,
            )
            file_contexts.extend(hapi_contexts)

            # Next.js file-based route exports (pages/ and app/ directories)
            nextjs_contexts = _extract_nextjs_usage_contexts(
                tree, pf.source, pf.path, global_symbols, pf.line_offset, nodes,
            )
            file_contexts.extend(nextjs_contexts)

            # Library exports from index files (index.ts, index.js, etc.)
            library_contexts = _extract_library_export_contexts(
                tree, pf.source, pf.path, global_symbols, pf.line_offset, nodes,
            )
            file_contexts.extend(library_contexts)

            # SPA bootstrap calls (createRoot, ReactDOM.render, hydrateRoot, etc.)
            try:
                pf_name = str(pf.path.relative_to(repo_root))
            except ValueError:  # pragma: no cover - defensive
                pf_name = str(pf.path)
            file_mod_sym = global_symbols.get(pf_name)
            if file_mod_sym is not None:
                bootstrap_contexts = _extract_app_bootstrap_contexts(
                    tree, pf.source, pf.path, file_mod_sym, pf.line_offset, nodes,
                )
                file_contexts.extend(bootstrap_contexts)

                # HTTP/GraphQL server-handler calls (startStandaloneServer,
                # runHttpQuery, executeHTTPGraphQLRequest, http.createServer
                # family, bare createServer). These UCs feed the usage:kind:call
                # patterns in graphql.yaml / node-http.yaml (WI-tisam, INV-rolul).
                http_handler_contexts = _extract_http_handler_contexts(
                    tree, pf.source, pf.path, file_mod_sym, pf.line_offset, nodes,
                )
                file_contexts.extend(http_handler_contexts)

                # Electron preload scripts: a contextBridge exposure in this
                # file, or the file a webPreferences.preload literal names
                # (electron.yaml api_bridge / preload_script; WI-jilik).
                file_contexts.extend(_extract_electron_preload_contexts(
                    tree, pf.source, pf.path, pf_name, file_mod_sym,
                    global_symbols, pf.line_offset, nodes,
                ))
            found = file_contexts
        return found

    # Each file's Pass 3 returns its contexts, so forked workers may share the
    # files out; they are added in file order.
    context_outcomes = files_in_workers(parsed_files, contexts_of, run)
    for index, pf in enumerate(parsed_files):
        count_step(pf.path, len(pf.source))
        contexts_found = file_outcome(context_outcomes, index, pf, contexts_of, run)
        if contexts_found is not None:
            all_usage_contexts.extend(contexts_found)
    stage_end()
    # The registration contexts recorded in Pass 2 go after the framework
    # extractors' own (route, bootstrap, preload) contexts of the same calls.
    all_usage_contexts.extend(registration_contexts)

    # Extract inheritance edges (META-001: base_classes metadata -> extends/implements edges)
    # Build multi-value class lookup for disambiguation (INV-015)
    classes_by_name: dict[str, list[Symbol]] = {}
    for sym in all_symbols:
        if sym.kind == "class":
            if sym.name not in classes_by_name:
                classes_by_name[sym.name] = []
            classes_by_name[sym.name].append(sym)
    inheritance_edges = _extract_inheritance_edges(
        all_symbols, classes_by_name, parsed_files, run, package_index,
    )
    all_edges.extend(inheritance_edges)

    # Extract decorator edges (INV-012: decorators metadata -> decorated_by edges)
    decorator_edges = _extract_decorator_edges(all_symbols, global_symbols, run)
    all_edges.extend(decorator_edges)

    # Extract type reference edges (WI-jivip: type-level dependency tracking)
    type_ref_edges = _extract_type_reference_edges(all_symbols, parsed_files, run)
    all_edges.extend(type_ref_edges)

    run.files_analyzed = files_analyzed
    run.files_skipped = files_skipped
    run.duration_ms = int((time.time() - start_time) * 1000)

    # WI-juzaj: package.json declarations (direct) and lockfile entries
    # (transitive) give JS/TS boundary nodes a ``directness`` stamp.
    from hypergumbo_lang_mainstream.npm_deps import parse_npm_dependencies
    npm_manifest = parse_npm_dependencies(repo_root)

    return JsAnalysisResult(
        symbols=all_symbols,
        edges=all_edges,
        usage_contexts=all_usage_contexts,
        run=run,
        dependency_manifest=npm_manifest if npm_manifest.scoped else None,
        import_scopes=import_scopes,
    )
