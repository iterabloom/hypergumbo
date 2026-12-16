# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python AST analysis pass.

This analyzer uses Python's built-in ast module to extract symbols and
relationships from Python source files, with no external dependencies.

How It Works
------------
Analysis proceeds in two passes for cross-file resolution:

**Pass 1 - Symbol Collection:**
- Parse each .py file with ast.parse()
- Extract every function and class as a symbol, at any nesting depth
  (INV-mofav — nested and closure-local defs are emitted too)
- Extract methods nested inside classes
- Emit the non-callable symbol kinds too: ``variable`` (module-level
  assignments), ``field`` (class-body assignments, dataclass / annotated
  attributes included),
  ``file`` (the anchor top-level calls attribute to; emitted only for a module
  with executable module-level code or a docstring, otherwise the orchestrator
  synthesizes it), and
  route markers (``kind="function"`` + ``meta.framework_role="route"``)
- Build import mappings for cross-file resolution
- Compute stable_id (signature-based) and shape_id (structure-based)
- Extract rich metadata (decorators, base classes, parameters) per ADR-3aaa

**Between the passes (repo-wide):**
- Alias names re-exported by ``__init__.py`` and by plain facade modules, so
  ``from pkg import helper`` resolves to the defining module's symbol
- Type unannotated parameters from their call sites, keeping a position only
  when every call site across the repo agrees on one type
- Build every class's ``__init__`` field-type map once, keyed by class id, so
  ``obj.field.method()`` binds in files that only import the class
- Resolve route registrations whose handler another file declares, through
  the registering file's imports (``_resolve_imported_route_handlers``)
- For Django trees, build the model-relation index, then admit model
  ``@property`` getters that return a manager or QuerySet
  (``_collect_django_property_managers``, a monotone fixed point, WI-valav),
  then type ``setUp`` fixture fields (``self.x = Model.objects.create(...)``)

- Map every dotted module to the ONE file it names (``_ModuleFiles``: the
  importer's own ``sys.path`` directory and pytest's configured
  ``pythonpath`` first, then the source roots, every ``src`` directory and
  the repository root, with each directory the importer's own module-level
  code adds (``_sys_path_edits``) placed where that statement puts it:
  ``sys.path.insert(n, d)`` at index ``n``, so ``insert(0, d)`` comes
  before everything, and ``sys.path.append(d)`` last (a file's edits apply
  to its own imports only); several files are a tie, none is a library; a
  module none of them holds, that is neither the standard library's nor a
  declared dependency, is asked of the importer's own and ancestor
  directories). A file's calls look an import up there
  (``_ImportedFileResolver``), never by a
  dotted-suffix match over every module of the run (ADR-0064)
- Hand each file's imports to the shared call resolution as a table of files
  (``_import_scope``, ``AnalysisResult.import_scopes``)

**Pass 2 - Edge Extraction:**
- Walk AST to find function/method call sites. Three kinds of block are
  walked: each function body (under its symbol), module code (under the file
  anchor), and each class body's own statements (under the innermost class,
  found by AST node id -- WI-muzav-nugak). A class body runs when the class is
  defined, so ``f = models.CharField(...)`` is a call site like any other
- Resolve callees using local symbols first, then imports. The local table
  (``FileAnalysis.symbol_by_name``) and the run-wide ``(module, name)`` table
  built from it key every declaration by its FULL SCOPE CHAIN: ``f`` / ``A``
  at module level, ``A.B`` and ``A.B.go`` for a nested class and its method,
  ``outer.Local`` / ``outer.inner`` for a class or function declared in a
  function. A key without a dot is therefore a module-level binding, which is
  all a bare name can mean outside a function: a bare-name call cannot reach a
  method or a class nested in a class (a class body is not an enclosing
  scope), and a bare key for them would bind ``open(...)`` / ``list(...)`` to
  same-named methods and let a nested ``Outer.LoginView`` answer for a
  module-level ``LoginView`` (WI-barip, WI-hahud). Inside a function, the
  function's own nested defs and local classes are its frame's bindings
  (``_lexical_def``); a member is reached from its class (``_class_member``).
  A name holding a function is a call of that function: a module-level
  ``f = g`` (``function_aliases``), and a local the body binds exactly once,
  by ``h = g`` (``_function_local_aliases``; any other binding of the name
  in the body, a parameter included, refuses it)
- Detect ``self.method()`` calls from the OWN body of the class ``self``
  denotes, found by POSITION per code block -- the innermost frame binding
  ``self`` must be a non-static method (``_self_receiver_class_id`` over
  ``methods_by_class_id``, WI-kutal) -- which also reaches a class nested in
  that body as ``self.<Nested>()``. A miss is an inherited (or absent) method:
  its unresolved edge carries ``enclosing_class`` / ``enclosing_class_id`` so
  the ``inherited_calls`` linker walks the MRO, and an unresolved
  ``self.field.method()`` carries ``inherited_field_receiver`` the same way
- Detect self.field.method() calls using field type inference from __init__
- Walk a dotted name from what its ROOT denotes (``_resolve_dotted_name``): a
  class in scope, a from-import, an imported module; then one member at a
  time, a class's own body or a module's names. So ``Outer.Inner()``,
  ``Outer.Inner.make()``, ``Outer.Inner.Deep()`` and ``mod.Outer.Inner()``
  reach the nested class or its member, in this file or through the import,
  and never a same-named class under another owner. A call on what a call
  returns (``Outer.Inner().go()``, ``Client().send()``,
  ``get_client().send()``) is typed like its assigned form
  (``_returned_class``). Only a member of the class's OWN body binds; an
  inherited one keeps its unresolved edge, with the receiver's class as
  ``receiver_type_hint`` for the ``inherited_calls`` linker
- Detect ClassName() instantiation patterns as ``instantiates`` edges
  (``ast_new``); a PascalCase external import or ``module.ClassName()`` too,
  unresolved (WI-jubag)
- Track return type annotations for variable type inference, including a
  multi-hop receiver ``obj.a.b.method()`` walked hop by hop through declared
  return types, where any failed hop yields no hint
  (``_chain_receiver_class_from_return_types``, WI-fikoh)
- Create import edges from files to imported symbols
- Annotate call edges with dataflow access modes (``annotate_dataflow_ast``)

Between the passes, every ``pyproject.toml`` under the repo is parsed once
(``py_deps.parse_python_dependencies``). The module lookup reads it, so a module
whose top-level name is a declared dependency is never taken for a file near the
importer (``_ModuleFiles``). It is also returned as the
``AnalysisResult.dependency_manifest``,
which ``ir.create_boundary_nodes`` uses to stamp boundary nodes for declared
dependencies with ``meta["directness"]``; every boundary node stays tier 3 (ADR-0041).

Detected Patterns
-----------------
- Function calls: helper(), module.func()
- Method calls: self.method(), obj.method(), self.field.method()
- Class instantiation: ClassName()
- Inheritance: ``extends`` edges from a class to its bases. A base named
  through an import of an out-of-tree module (``unittest.TestCase``, or a
  bare ``TestCase`` from ``from unittest import TestCase``) is external,
  never bound to an in-repo class sharing its last segment (WI-ratid)
- Decorators: ``decorated_by`` edges from the decorated symbol to the decorator
- Framework dispatch: ``dispatches_to`` edges for returned closures
  (``dispatch_kind="closure_factory"``) and Django ``@receiver`` signals
- Bare references: ``references`` edges where a symbol is named but not called
- Property reads: ``obj.prop`` on a typed instance whose attribute is a
  ``@property`` getter emits an unresolved ``calls`` edge carrying
  ``receiver_type_hint``, since reading it runs code; the ``inherited_calls``
  linker mints the resolved edge to the getter
- Builtin and unknown callees: bare calls to builtins (``print``, ``open``) emit
  unresolved ``calls`` edges whose dst module is ``builtins``, and bare names
  that are not imported or locally bound emit ``external`` unresolved edges;
  names bound in an enclosing scope are skipped (no stub fact says "a local
  value": the shared pass would read the name through the file's table)
- Every unresolved call goes out through ``make_unresolved_edge``
  (``_call_stub``) with the facts of its site: ``qualifier`` for
  ``mod.f()`` / ``name.m()`` / ``root.a.m()`` on an import,
  ``enclosing_class`` (+ ``super_receiver`` for ``super().m()``),
  ``receiver_type_hint``, ``inherited_field_receiver``, and, for a method
  called on an untyped receiver, what the code says its value is
  (``_receiver_value_facts``): ``receiver_builtin_value`` when every value
  it can hold is a builtin value (a literal, ``[]``, ``dict()``), or
  ``receiver_produced_by`` naming the one callee whose result it holds
  (``F.col(c).max()`` -> ``col``), facts the method-call-recovery linker
  may refuse a guess on; a bare call carries none (ADR-0064)
- External receiver typing: a receiver built by a catalogued or imported
  constructor (``f = open(p)``, ``s = socket.socket()``, ``Path(raw)``), an
  annotated parameter, or an allowlisted derivation of one (``d / "f"``) makes
  ``recv.method()`` emit an unresolved edge naming the receiver's module, so
  io-boundaries and taint can match it. See ``_receiver_type`` (the single
  receiver predicate), ``_external_constructor_type`` (binding-checked against
  imports), ``EXTERNAL_CONSTRUCTOR_TYPES`` (derived from the I/O catalogue) and
  ``_member_return_type`` (a member's declared return type on a typed receiver,
  from ``library_signatures``, WI-tumol; ``TYPE_PRESERVING_MEMBERS`` is the
  subset that keeps the receiver's type). A library FACTORY types its result
  from its signature row (``w = csv.writer(f)`` -> ``_csv.Writer``,
  ``urllib.request.build_opener``; ``_library_producer_type``, WI-kozaj), and a
  dotted field path is a receiver of its own: ``self.conn`` typed in
  ``__init__``, and ``svc.conn`` / ``self.svc.conn`` one hop through a
  project-class field (INV-mumov). A chain rooted at a from-imported object
  (``from flask import request; request.args.get()``) is named by its
  import-anchored path (``flask.request.args``), as it is under ``import
  flask``; a binding of the project gets no path and keeps the ``external``
  placeholder (``_from_import_receiver_path``)
- Scope of an import: an ``import`` inside a function binds only in that
  function and the functions nested in it (``_extract_scoped_imports``).
  While the edge pass walks a function, ``imports`` / ``module_imports`` hold
  the file's tables with that function's own imports, and its enclosing
  functions' imports, layered over them (``_function_import_tables``), so two
  functions that bind one name to different modules each read their own. The
  file tables keep a function-local name only when it has one meaning in the
  file. Each call site also reads the maps narrowed by
  ``ScopeStack.value_shadowed()`` -- a parameter or local named like an
  import (``def f(socket): socket.socket(h)``) or like a builtin constructor
  is a value and types nothing, while a function-local ``import`` stays live
  (INV-dulum). A lambda or comprehension
  body extends the caller's frame (``ScopeStack.enter_subscope``), so its
  parameters shadow builtins like any other binding (WI-safit)
- Call-edge tags: ``io_mode`` records a literal mode argument (``open(p, "w")``),
  and ``call_arg_shape="literal_only"`` marks calls passing only constants whose
  receiver cannot carry taint (no receiver, or an imported module)
- Module attribute reads: os.environ, sys.argv, sys.path — bare
  (non-called) ``imported_module.attribute`` accesses, and the same read on an
  object bound by a from-import (``from flask import request; request.data``
  reads ``flask.request.data``). A from-import binding of the project itself
  emits no phantom: it takes the in-tree ``references`` retargets or nothing.
  Emits
  ``module_attr_ref`` edges so IO-primitive catalog ``attributes:``
  entries become reachable by ``io-boundaries`` (WI-guhok).
- Imports: from X import Y, import X
- Django URL patterns: path(), re_path(), url() calls
- Flask / FastAPI / flask-restful URL rules: the call-based registration
  family in ``FLASK_URL_FUNCTIONS`` — ``add_url_rule``, ``add_api_route``,
  ``add_resource``
- Starlette routes: ``Route(...)`` / ``WebSocketRoute(...)`` constructor calls,
  which are constructor-shaped rather than method-shaped and so take their own
  extraction path (``_extract_starlette_usage_contexts``)
- Django ORM I/O: queryset and manager calls routed to db_read / db_write /
  db_compose (lazy combinators such as filter / order_by / all). Evaluating a
  QuerySet (a ``for``, a comprehension, an index, ``list(qs)``) emits a
  ``calls`` edge to ``django.db.models.__iter__`` / ``__aiter__`` /
  ``__getitem__`` with ``call_construct="protocol"`` (WI-fasap); instance
  writes include ``super().save()`` / ``super().delete()`` in an override
  (WI-sihoh); a reverse-relation manager's ``add`` / ``remove`` / ``clear`` /
  ``set`` are writes (WI-gulaz). The constants block above
  ``DJANGO_ORM_MODULE`` records each rule's rationale and what is still
  deferred

Route Detection Architecture
-----------------------------
Call-based URL routing (Django path(), Starlette Route(), Flask-RESTful
add_resource()) produces two outputs that serve different downstream consumers.
Flask add_url_rule() and FastAPI add_api_route() produce only the first
(UsageContext records, the YAML-only path) and emit no route marker:

1. **UsageContext records** — matched by YAML framework patterns (django.yaml,
   flask.yaml, fastapi.yaml, flask-restful.yaml, starlette.yaml) to enrich
   *handler* symbols with ``concept: route`` metadata.
   This lets the enrichment layer tag view functions as route handlers.

2. **Route-marker symbols** — ``kind="function"`` with
   ``meta.framework_role="route"`` (ADR-0027; there is no
   ``route`` symbol kind), consumed by the ``route_handler`` linker to create
   ``dispatches_to`` edges from route entities to handler symbols. These are
   first-class nodes in the IR representing the route itself.

The handler reference of a registration (``symbol_ref``, and the marker's
``handler_ref``) is resolved in the registering file by Python's scoping rule
(``_resolve_local_ref``): the root name is a def or class of an enclosing
function of the call, else a module-level binding, and a dotted reference
(``Outer.LoginView``) is walked member by member. A reference rooted at an
import (``views.LoginView``, or a bare ``index`` after ``from .views import
index``) is not a declaration of this file, whatever local class shares its
last segment: it is resolved between the passes, once every file's symbols
are registered, by walking the same dotted name from the import that binds
its root (``_resolve_imported_route_handlers``). Either way the handler's id
goes on the UsageContext and on the route marker (``handler_ref``), so the
route-handler linker binds it by id; ``view_name`` stays the fallback for a
view the tree does not declare.

Both are derived from the same extraction pass (_extract_django_usage_contexts,
_extract_flask_usage_contexts, _extract_starlette_usage_contexts). Route symbols
are created from the UsageContext metadata at the callsite. This avoids duplicating
the AST-walking logic while preserving both outputs. Go and JS/TS analyzers follow
the same dual-output pattern.

Registration Usage Contexts
---------------------------
A call that hands a library a callable of the repository is recorded too:
``app.on_startup.append(open_pool)``, ``fire.Fire(Calculator)``,
``app.install(AuthPlugin())``, ``app.register_error_handler(404, on_404)``,
``app.command()(download)``. The library calls the callable later and
nothing in the tree does, so without a record it has only a ``references``
edge. ``_extract_registration_usage_contexts`` writes one UsageContext per
argument (positional, keyword, or an element of a list / dict literal given
as one) that names, or constructs, a function, method or class of the tree:
kind ``call``, the callee as written, position ``args[i]`` /
``kwargs[name]`` (with ``[i]`` / ``[key]`` for an element), ``symbol_ref``
the callable, metadata ``receiver``, ``method``, the leading string-literal
arguments (``args``) and ``instance``. It records an argument only when a
shipped ``usage:`` row could match the callee's name at that position
(``framework_patterns.usage_row_names_call``): the framework files are the
only list of call names. A callee of the tree is an ordinary call and is not
recorded; a call a route extractor above owns (``DJANGO_URL_FUNCTIONS``,
``FLASK_URL_FUNCTIONS``) is left to it; a handler or callee bound by an
import is settled between the passes (``_settle_registrations``).

ID Schemes
----------
- **stable_id**: sha256 over the v6 tuple, anchored on the file-anchored
  ``containing_stable_id`` (ADR-0035 §1). Functions and methods use the typed tier
  (``make_typed_stable_id``: kind, normalized signature, visibility, decorators,
  ``name``, ``qualified_name``, plus an ``:async`` marker for an ``async def``);
  the hashed signature text is never cut, so every ``def`` normalizes. The
  untyped formula (``_compute_stable_id``: kind, param count, arity flags,
  decorators, ``name``, ``qualified_name``, ``occurrence_index`` and the
  same ``:async`` marker) is the one a class takes; for a ``def`` it is only a
  defensive fallback. The tier of a ``def`` is chosen in one place,
  ``python_callable_stable_id``, which ``jupyter.py`` also calls for a notebook's
  functions. The ``qualified_name`` hashed is the chain of enclosing classes and
  functions, each ``def`` labelled by its name, hashed signature, decorators and
  ``async`` (``python_scope_labels``), so the locals of a ``@property`` getter and its
  setter, or of two redefinitions of ``def f``, do not tie (history: WI-finam).
  The chain also has each branch arm between two scopes, by its keyword
  (``if`` / ``else`` / ``try`` / ``except`` / ``finally``; ``python_scope_labels(..., arms=True)``), so the two ``def f`` of a
  ``try`` / ``except`` do not tie either; two arms of one keyword in one scope
  still do. A method hashes its class's name, the arms between the class and the
  ``def``, and its own name (``python_method_stable_id``); the rest of the chain
  reaches it through its ``containing_stable_id``, the class's id. The chain is
  identity only: the ``Symbol.qualified_name`` field keeps the in-module names.
  It does NOT survive a rename or a move (ADR-0035 §2): both the name and
  the containing file feed the hash. Use ``fingerprint`` to join a symbol across a
  rename (INV-zudob).
- **shape_id**: sha256 of AST structure (control flow, nesting).
  Detects clones with different variable names.

Rich Metadata (ADR-3aaa)
------------------------
Symbols include structured metadata in `meta` dict:
- **decorators**: List of decorator info with name, args, kwargs.
  Example: `[{"name": "app.get", "args": ["/users"], "kwargs": {"tags": ["api"]}}]`
- **base_classes**: List of base class names for classes.
  Example: `["BaseModel", "Generic[T]"]`. A base that is not a dotted name
  (a call such as ``namedtuple("P", "x y")``) names no class and is not
  listed (WI-bosor).
- **parent_base_classes**: on a method, its class's ``base_classes`` list
  (absent for a baseless class), so a framework rule keyed on a method name
  plus a parent base class can fire (flask-restful's ``get`` on a
  ``Resource``, Graphene's ``resolve_*`` on an ``ObjectType``), as in the
  Java and Objective-C analyzers.
- **parameters**: List of parameter info for functions/methods.
  Example: `[{"name": "x", "type": "int", "default": False}]`
- **return_type**: the unparsed return annotation, when present.
- **nesting_parent**: the immediately enclosing function's name, on nested defs.
- **constructed_from**: on a ``variable`` bound from a call, the callee's dotted
  name (``declarative_base``), constructor and factory alike.
- **decorator_receivers**: on a function or method whose decorator is a
  method of a module-level name a library made, what made it plus the rest of
  the decorator, spelled through the imports: ``typer.Typer.command`` for
  ``@users_app.command()`` after ``users_app = typer.Typer()``,
  ``click.group.command`` under a ``@click.group()`` function,
  ``ariadne.ObjectType.field``; space-separated, one per such decorator
  (``_scan_receiver_makers``). Rows read it with ``meta_match``, so a
  framework's decorator is matched by what its receiver IS, not by the
  variable's name.
- **router_prefix**: on a function or method decorated through a FastAPI
  ``APIRouter(prefix=...)`` variable (``@v2_router.get``), the resolved prefix
  (``_scan_router_prefixes``).
- **fields** / **field_type_ids**: on a class, its ``__init__`` field -> project
  type name, plus type id where that id is trustworthy, for the
  ``inherited_calls`` linker's ``self.field.method()`` walk (WI-hiziz, WI-supat).
- **concepts** (file node): ``[{"concept": "main_guard", "framework": "python"}]``
  when the module has an ``if __name__ == "__main__":`` guard, which
  ``entrypoints`` reads for script entry-point detection.

Why This Design
---------------
- Built-in ast module requires no dependencies and handles all Python syntax
- Two-pass approach enables cross-file call resolution via imports
- ``_enclosing_function_chain`` distinguishes top-level from nested functions;
  the col_offset == 0 heuristic only decides ``is_exported``, and a module-level
  ``__all__``, when present, overrides the leading-underscore rule there
- Import resolution handles both absolute and relative imports
- Rich metadata feeds YAML-driven framework pattern enrichment (ADR-3aaa)

IMPORTED TYPE NAMES (WI-palus). Every type a typed
stable id hashes is written through the file's ``from ... import`` and ``import ... as`` bindings
(``python_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.

FIRST-PASS CACHE (ADR-0068, WI-kukor). With ``HYPERGUMBO_PY_PASS1_CACHE``
naming a directory, ``_extract_file_analysis_cached`` stores each file's
first-pass ``FileAnalysis`` under a hash of everything that pass reads (the
file's bytes and path, the repo and source roots, the analyzer identity) and
loads it on a later run. The pass is pure in those inputs: its symbols carry
no run id, and the second pass, which mutates them, runs after the entry is
written. Off by default; the oracle's L0 comparison is its gate.

SECOND-PASS READS (ADR-0068 step 8). The second pass reads tables that every
file's first pass fed (the global symbol table, the import map, inferred
parameter types and so on). ``_pass2_tables`` hands those tables to the pass
through one dict; when ``PASS2_TAP`` returns a ``Recorder`` for a file, each
table is wrapped so its lookups are recorded with fingerprints of their
answers, and a later run can replay them to tell whether the file's edges can
have changed. The wrappers only observe, so a recorded survey is
byte-identical to a plain one. Off by default (``PASS2_TAP`` is None).

SECOND-PASS REUSE (ADR-0068 step 9). With ``HYPERGUMBO_PY_PASS2_CACHE``
naming a directory, ``_pass2_cached`` stores each file's second-pass edges
with the recorder of its reads, keyed like the first pass. A later run reuses
the edges as stored when the file's bytes are unchanged and every read
answers the same (``Recorder.matches``); when the reads answer the same once
locations are dropped and keys naming moved nodes are re-pointed
(``Recorder.repointed``), it reuses them with those nodes' ids re-pointed and
their edge ids minted again (``_repointed``), and stores the refreshed entry;
otherwise it redoes the file. Off by default; the gate is the oracle's L0
comparison over replayed history.
"""
import ast
import builtins
import dataclasses
import functools
import hashlib
import os
import pickle  # nosec B403 - our own cache entries, keyed by content hash
import warnings
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, Callable, Iterable, Iterator, Mapping, NamedTuple, Sequence, TypeVar, cast

from hypergumbo_core.axis_meta_keys import call_family_edge_types
from hypergumbo_core.dataflow import annotate_dataflow_ast, get_dataflow_config
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, ShapeId, Span, StableId, Symbol, UsageContext, _compute_edge_key, make_pass_id, mint_edge_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    assemble_stable_id,
    distinguish_same_line_ids,
    make_file_id,
    make_file_stable_id,
    make_symbol_id,
    make_unresolved_edge,
    mint_shape_id,
    make_route_symbol,
    make_typed_stable_id,
    layout_free,
    visibility_from_modifiers,
    FileTypeNames,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    MergeAnchor,
    last_segment,
    register_analyzer,
)
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.library_signatures import load_library_member_types, load_library_tuple_returns
from hypergumbo_core.qualified_name_axis import QUALIFIED_NAME_SEPARATORS
from hypergumbo_core.recorded_reads import Recorder, Repointer, translated
from hypergumbo_core.ast_walk import walk_module
from hypergumbo_core import resolved_by
from hypergumbo_core.symbol_resolution import LookupResult, SymbolResolver
from hypergumbo_lang_mainstream._pyscope import NestedDef, Scope, ScopeStack


def find_python_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all Python files in the repository, excluding common non-source dirs."""
    yield from find_files(repo_root, ["*.py"], max_files=max_files)


def _python_visibility_modifiers(name: str) -> list[str]:
    """Derive visibility modifiers from Python naming convention.

    Single underscore prefix (``_name``) = private.
    Double underscore prefix without trailing double underscore (``__name``)
    = private (name-mangled).
    Dunders (``__name__``) are special methods, not private.
    No prefix = public (empty list, since Python has no explicit modifier).
    """
    # Strip qualified prefix: "Class._method" → check "_method"
    short = name.rsplit(".", 1)[-1] if "." in name else name
    if short.startswith("_") and not (short.startswith("__") and short.endswith("__")):
        return ["private"]
    return []


def _extract_module_all(tree: "ast.Module") -> frozenset[str] | None:
    """Extract the module-level ``__all__`` name set from *tree*.

    The module-level ``__all__`` list declares the public API surface
    of a Python module. When present, only names in ``__all__`` are
    flagged ``is_exported=True``; all other top-level symbols remain
    un-exported regardless of naming convention (WI-gipag).

    Returns the frozenset of string names in ``__all__`` (possibly
    empty), or ``None`` if the file does not define a module-level
    ``__all__`` assignment. The ``None`` vs empty-set distinction
    matters because the callers use it to decide between
    ``__all__``-driven filtering and the fallback leading-underscore
    rule.

    Supported forms:
    - ``__all__ = ["foo", "bar"]``       (list literal)
    - ``__all__ = ("foo", "bar")``       (tuple literal)
    - ``__all__: list[str] = ["foo"]``   (annotated assignment)

    Non-literal forms (``__all__ = other_module.__all__``,
    ``__all__ += ["baz"]``, list comprehensions) are not
    interpreted — they are rare and would require evaluation. The
    caller treats "unparseable ``__all__``" the same as "no
    ``__all__``" and falls back to the leading-underscore rule.
    """
    for node in tree.body:
        target_name: str | None = None
        value: ast.expr | None = None

        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == "__all__":
                target_name = "__all__"
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            target = node.target
            if isinstance(target, ast.Name) and target.id == "__all__":
                target_name = "__all__"
                value = node.value

        if target_name is None or value is None:
            continue

        if isinstance(value, (ast.List, ast.Tuple)):
            names: list[str] = []
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    names.append(elt.value)
                # Anything non-literal (e.g., a Name reference, a call)
                # makes the __all__ interpretation ambiguous. Return
                # None to fall back to the leading-underscore rule.
                else:
                    return None
            return frozenset(names)
        # __all__ set via a non-literal expression — unparseable.
        return None
    return None


def _is_python_top_level_exported(
    name: str, module_all: frozenset[str] | None,
) -> bool:
    """Return True if *name* is part of the Python module's public API.

    When the module has an ``__all__`` list, membership in
    ``__all__`` is authoritative (WI-gipag). Otherwise, the leading-underscore
    convention applies — names not starting with ``_`` are public.
    Dunders (``__name__``) are never considered exported by this rule;
    they are special methods / module hooks, not user-facing API.
    """
    if module_all is not None:
        return name in module_all
    if name.startswith("_"):
        return False
    return True


def normalize_python_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Python signature for typed stable_id (spec §6 typed tier).

    The shared names-first normalizer keeps each parameter's text after its
    first ``:``, so it would drop the stars of an annotated ``*args: int`` /
    ``**kw: str``. When such a parameter is present, each parameter is
    normalized on its own by that same normalizer and the starred one is
    written ``*<Type>`` / ``**<Type>`` (WI-gikif), as Kotlin writes
    ``vararg <Type>`` (``normalize_kotlin_signature``):
    ``(x: int, *a: str, **k: bytes)`` -> ``(int,*str,**bytes)``. A signature
    with no annotated star parameter takes the shared result unchanged (an
    unannotated ``*args`` keeps its name, as any unannotated parameter does).
    """
    from hypergumbo_core.analyze.base import (
        find_matching_paren,
        normalize_signature_names_first,
        split_params_top_level,
    )
    norm = normalize_signature_names_first(
        signature, type_params, return_sep="->", skip_self=True,
    )
    if norm is None or signature is None:
        return norm
    close = find_matching_paren(signature, 0)
    params = [p.strip() for p in split_params_top_level(signature[1:close])]
    if not any(p.startswith("*") and ":" in p for p in params):
        return norm
    types: list[str] = []
    for p in params:
        stars = len(p) - len(p.lstrip("*")) if ":" in p else 0
        one = normalize_signature_names_first(
            f"({p[stars:]})", type_params, return_sep="->", skip_self=True,
        )
        if one is not None and one != "()":  # ``self`` / ``cls`` hash nothing
            types.append("*" * stars + one[1:-1])
    tail = normalize_signature_names_first(
        "()" + signature[close + 1:], type_params, return_sep="->", skip_self=True,
    )
    return f"({','.join(types)}){(tail or '()')[2:]}"


def _make_symbol_id(path: str, line: int, end_line: int, name: str, kind: str) -> NodeId:
    """Generate location-based ID in format {lang}:{file}:{start}-{end}:{name}:{kind}."""
    return make_symbol_id("python", path, line, end_line, name, kind)


def _class_key(class_symbol: Symbol) -> str:
    """The key a class takes in the name registries: its full in-module chain.

    ``A`` for a module-level class, ``A.B`` for a class nested in ``A``,
    ``outer.Local`` for one declared in a function: the chain
    ``qualified_name`` carries. ``Symbol.name`` cannot be the key: for a
    nested class it is the innermost name alone, so ``A.B`` and ``Z.B`` would
    share one entry and the later registration would answer every reference
    to either, and a bare ``B`` -- which Python can only bind at module level
    or in an enclosing function -- would reach a class it cannot name.
    ``Symbol.name`` itself is left as it is: it is an input of ``stable_id``.
    """
    return class_symbol.qualified_name or class_symbol.name


def _class_member(
    owner: Symbol,
    attr: str,
    local_symbols: dict[str, Symbol],
    sym_by_path_name: dict[tuple[str, str], Symbol] | None = None,
) -> Symbol | None:
    """What class ``owner``'s OWN body binds ``attr`` to: a method, a nested
    class or a class attribute, or ``None``.

    One hop of a dotted name (``A.B``, ``A.B.go``): the member is registered
    under the owner's chain plus its own name (:func:`_class_key`). Read from
    this file's registry when the owner is declared here, else from the
    run-wide ``(path, key)`` index, so a class imported from another module
    walks the same way. Inherited members are not found: the inherited-calls
    linker owns the MRO.
    """
    key = f"{_class_key(owner)}.{attr}"
    found = local_symbols.get(key)
    if found is not None and found.path == owner.path:
        return found
    if sym_by_path_name is not None:
        return sym_by_path_name.get((owner.path, key))
    return None


def _is_class(symbol: Symbol | None) -> bool:
    """Whether a resolved callee is a class: calling it constructs it."""
    return symbol is not None and symbol.kind == "class"


def _dotted_parts(expr: ast.AST) -> list[str] | None:
    """``A.B.C`` as ``["A", "B", "C"]``; ``None`` when the expression is not
    a Name or an attribute chain rooted at one."""
    parts: list[str] = []
    current = expr
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    parts.reverse()
    return parts


#: ``scopes_at(node)``: the registry prefixes of the scopes whose own defs a
#: bare name at ``node`` can reach, innermost first -- each enclosing FUNCTION
#: (``outer``, ``A.method``), and the enclosing class body when ``node`` is a
#: statement of that body. The module itself is not listed: it is the bare key.
_ScopesAt = Callable[[ast.AST], Sequence[str]]


def _resolve_local_ref(
    expr: ast.AST,
    at: ast.AST,
    symbol_by_name: dict[str, Symbol],
    scopes_at: _ScopesAt | None = None,
) -> Symbol | None:
    """The declaration of THIS file a route registration's handler expression
    names (``index``, ``LoginView``, ``Outer.LoginView``), or ``None``.

    Python's rule, read off the chain-keyed registry: the ROOT name is a def
    or class of an enclosing function of the registration (``scopes_at``),
    else a module-level binding; each further segment is a member of the
    class the walk has reached. So a class nested in another class, or local
    to some other function, is never what a bare name means, and
    ``views.LoginView`` -- rooted at an import, which this file does not
    declare -- is never answered by a local ``LoginView``.
    """
    parts = _dotted_parts(expr)
    if parts is None:
        return None
    current: Symbol | None = None
    for prefix in (scopes_at(at) if scopes_at is not None else ()):
        current = symbol_by_name.get(f"{prefix}.{parts[0]}")
        if current is not None:
            break
    if current is None:
        current = symbol_by_name.get(parts[0])
    for attr in parts[1:]:
        if current is None or current.kind != "class":
            return None
        current = symbol_by_name.get(f"{_class_key(current)}.{attr}")
    return current


def _local_ref_id(
    expr: ast.AST,
    at: ast.AST,
    symbol_by_name: dict[str, Symbol],
    scopes_at: _ScopesAt | None,
) -> NodeId | None:
    """:func:`_resolve_local_ref`, as the symbol id a UsageContext carries."""
    found = _resolve_local_ref(expr, at, symbol_by_name, scopes_at)
    return found.id if found is not None else None


#: Route registrations whose handler this file does not declare: the
#: UsageContext and the handler expression's dotted parts (``("views",
#: "LoginView")``). Resolved through the file's imports once every file's
#: symbols are known (``_resolve_imported_route_handlers``).
_DeferredRefs = list[tuple[UsageContext, tuple[str, ...]]]


def _defer_route_ref(
    deferred: _DeferredRefs | None, ctx: UsageContext, expr: ast.AST | None,
) -> None:
    """Queue ``ctx`` for import resolution when its handler is still unknown."""
    if deferred is None or expr is None or ctx.symbol_ref is not None:
        return
    parts = _dotted_parts(expr)
    if parts is not None:
        deferred.append((ctx, tuple(parts)))


def _emit_module_level_assign_symbols(
    tree: "ast.Module",
    py_file: Path,
    module_all: frozenset[str] | None,
) -> list[Symbol]:
    """Emit ``Symbol(kind="variable", ...)`` for each top-level binding.

    Without this pass, ``from <mod> import NAME`` for any module-level
    constant (e.g. ``LANGUAGE_ALIASES``, ``PASS_VERSION``) misses the
    cross-file lookup and synthesises a tier-3 ``external_symbol``
    (WI-gafog).

    Walks ``tree.body`` (top-level statements only). Handles:

    * ``ast.Assign`` with one or more ``Name`` targets, including
      tuple/list-unpacking targets like ``A, B = 1, 2``.
    * ``ast.AnnAssign`` with a ``Name`` target (``X: int = 1`` or ``X: int``).

    Does NOT emit for:

    * ``ast.AugAssign`` (``X += 1``) — mutation, not a fresh binding.
    * Subscript or attribute targets (``X[0] = 1``, ``X.y = 1``).
    * Names defined inside class or function bodies — those are not
      module-level (the walk only inspects ``tree.body``).
    """
    out: list[Symbol] = []
    for node in tree.body:
        targets: list[ast.Name] = []
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    targets.append(t)
                elif isinstance(t, (ast.Tuple, ast.List)):
                    for el in t.elts:
                        if isinstance(el, ast.Name):
                            targets.append(el)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets.append(node.target)
        else:
            continue
        constructed_from = _constructed_from(node)
        for tgt in targets:
            line = tgt.lineno
            end_line = node.end_lineno or line
            span = Span(
                start_line=line,
                end_line=end_line,
                start_col=tgt.col_offset,
                end_col=node.end_col_offset or 0,
            )
            out.append(
                Symbol(
                    id=_make_symbol_id(str(py_file), line, end_line, tgt.id, "variable"),
                    name=tgt.id,
                    kind="variable",
                    language="python",
                    path=str(py_file),
                    span=span,
                    origin="",
                    origin_run_id="",
                    shape_id=_compute_value_shape_id(node, "variable"),
                    meta=(
                        {"constructed_from": constructed_from}
                        if constructed_from
                        else None
                    ),
                    modifiers=_python_visibility_modifiers(tgt.id),
                    is_exported=_is_python_top_level_exported(tgt.id, module_all),
                )
            )
    return out


def _callee_dotted_name(node: ast.AST) -> "str | None":
    """Render a call's callee as a dotted name, or None if it is not one.

    ``FastAPI()`` -> ``"FastAPI"``; ``fastapi.FastAPI()`` ->
    ``"fastapi.FastAPI"``. Qualification is KEPT (WI-nopod): a framework YAML
    keying on a namespaced callee needs it, and stripping it would make
    ``sqlalchemy.orm.declarative_base`` indistinguishable from a same-named
    local. A computed callee (``factories[k]()``) has no dotted name and
    yields None rather than a guess.
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _callee_dotted_name(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _constructed_from(node: ast.AST) -> "str | None":
    """The callee a binding's value comes from, for ``meta['constructed_from']``.

    Only an ``ast.Call`` value counts — ``TIMEOUT = 30`` is not a
    construction, and stamping the key on every variable would make it
    useless as a filter. Static analysis cannot tell a constructor from a
    factory (``declarative_base()``), and this deliberately does not try:
    it names the callee, which is what the AST supports and what a framework
    integration author actually keys on.
    """
    value = getattr(node, "value", None)
    if not isinstance(value, ast.Call):
        return None
    return _callee_dotted_name(value.func)


def _make_file_id(path: str) -> NodeId:
    """Generate ID for a Python file node (used as import edge source)."""
    return make_file_id("python", path)


def _make_module_id(module_name: str) -> str:
    """Generate ID for an external module (used as import edge destination)."""
    return f"python:{module_name}:0-0:module:module"


def _declared_return_type_name(symbol: "Symbol") -> str | None:
    """Read a callee's DECLARED return type from its home.

    The fact lives in ``Symbol.meta["return_type"]`` -- the registered
    meta key (``axis_meta_keys.py``) that java, luau and apex also
    populate, and whose sibling ``inferred_return_type`` names Python as an
    intended producer. It is stamped in Pass 1 at the two emit sites, where
    the annotation is in the AST and needs no re-parsing (ADR-0058,
    WI-ribak).

    ``Symbol.signature`` is NOT parsed for it: ADR-0058 forbids that, since
    the field is a DISPLAY string and the facts inside it have homes. Nor is
    ``FileAnalysis.method_return_types`` used -- ``py.py`` has its own
    :class:`FileAnalysis`, a different dataclass from the tree-sitter base's,
    and it never reaches the core linker that also needs this fact.

    THE NARROWNESS IS THIS READER'S POLICY: only a simple identifier infers,
    so ``Optional[Foo]`` and ``list[Foo]`` do not. Widening is a separate,
    measurable change.
    """
    declared = (symbol.meta or {}).get("return_type")
    if not isinstance(declared, str):
        return None
    # A FORWARD REFERENCE IS STILL A TYPE NAME (WI-fihun). ``-> "AnalysisRun"``
    # unparses WITH its quotes, which the identifier check below would reject
    # -- yet PEP 484 says a string annotation names exactly the type it spells,
    # and every type checker resolves it. Unquoting here is not a widening of
    # WHAT counts as a type, only of how it may be SPELLED. It is the shape a
    # self-referential factory (``cls.create() -> "Cls"``) always takes.
    if len(declared) >= 3 and declared[0] == declared[-1] and declared[0] in "'\"":
        declared = declared[1:-1]
    if declared.isidentifier():
        return declared
    return None


def _resolve_return_type_class(
    type_name: str,
    func_symbol: "Symbol",
    local_symbols: dict[str, "Symbol"],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], "Symbol"],
    resolver: "SymbolResolver | None" = None,
    sym_by_path_name: dict[tuple[str, str], "Symbol"] | None = None,
    imports_by_path: dict[str, dict[str, tuple[str, str]]] | None = None,
) -> "Symbol | None":
    """Resolve a return type name to a class Symbol.

    An annotation is a name in the DEFINING module's namespace, so that is
    searched first:
    1. The function's own module -- a class defined there
    2. The function's own module's IMPORTS (``imports_by_path``)
    3. The caller's local symbols, then 4. the caller's imports -- a fallback
       for when the defining module's namespace does not resolve the name

    Searching the caller first, or skipping step 2, would miss an imported
    return type (``trackerset.py``'s ``-> Store`` imported from
    ``store.py``, seen from a third module) and could bind a same-named class
    the CALLER happens to define, with a trusted ``receiver_type_id``
    (WI-fihun).

    Only returns symbols with kind == "class".

    Args:
        type_name: Simple class name (e.g., "ServiceClient").
        func_symbol: The function Symbol whose return type we're resolving.
        local_symbols: Symbols defined in the caller's file.
        imports: Import mappings from the caller's file.
        global_symbols: All symbols across the project.
        resolver: Optional SymbolResolver for efficient lookups.

    Returns:
        The class Symbol if found, None otherwise.
    """
    # 1. The defining module's own class.
    if sym_by_path_name is not None:
        sym = sym_by_path_name.get((func_symbol.path, type_name))
        if sym and sym.kind == "class":
            return sym
    # 2. The defining module's imports.
    sym = _imported_class(
        type_name, (imports_by_path or {}).get(func_symbol.path, {}),
        global_symbols, resolver,
    )
    if sym is not None:
        return sym
    # 3-4. Fallback: the caller's scope.
    sym = local_symbols.get(type_name)
    if sym and sym.kind == "class":
        return sym
    return _imported_class(type_name, imports, global_symbols, resolver)


def _imported_class(
    type_name: str,
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], "Symbol"],
    resolver: "SymbolResolver | None",
) -> "Symbol | None":
    """The class ``type_name`` names through one module's import table."""
    if type_name not in imports:
        return None
    module_name, original_name = imports[type_name]
    sym = _lookup_symbol_by_module(
        global_symbols, module_name, original_name, resolver=resolver
    )
    return sym if sym and sym.kind == "class" else None


def _chain_receiver_class_from_return_types(
    chain_attrs: list[str],
    root_class: "Symbol",
    local_symbols: dict[str, "Symbol"],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], "Symbol"],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], "Symbol"] | None,
    imports_by_path: dict[str, dict[str, tuple[str, str]]] | None = None,
) -> "Symbol | None":
    """Walk ``obj.a.b.method()``'s INTERMEDIATE hops through declared return
    types, returning the class that owns the final call — or None (WI-fikoh).

    The receiver-hint chain at the ``ast.Attribute`` / ``ast.Name`` branch
    handles only a ONE-hop receiver. Without this walk, ``ts.workspace.add()``
    — whose ``func.value`` is itself an ``ast.Attribute`` — would reach the
    ``external`` placeholder with no hint, leaving the method-call-recovery
    linker to fall back to line proximity.

    NOTHING HERE IS RE-DERIVED. ``_declared_return_type_name`` reads the fact
    from its home (``Symbol.meta["return_type"]``, WI-ribak) and already unquotes
    a forward reference (WI-fihun); ``_resolve_return_type_class`` resolves the
    name to a class Symbol. This only JOINS them, one hop at a time, so a
    three-hop chain works for the same reason a two-hop one does.

    EVERY FAILURE IS A HARD STOP, and that is the point. A minted
    ``receiver_type_hint`` is TRUSTED downstream — it bypasses gate_named_entry
    and the ambiguous_names net (test_py_annotated_receiver) — so a partially
    resolved chain must yield NO hint rather than the last class it was sure
    about. Returning ``root_class`` on a failed hop would name the wrong class
    with full confidence.

    The narrowness of ``_declared_return_type_name`` is inherited deliberately:
    only a simple identifier infers, so ``-> Optional[Store]`` and
    ``-> list[Store]`` stop the walk. Widening is a separate, measurable change.
    """
    if sym_by_path_name is None:  # pragma: no cover - always supplied in-tree
        return None
    cls = root_class
    for attr in chain_attrs[:-1]:
        member = _class_member(cls, attr, local_symbols, sym_by_path_name)
        if member is None or member.kind not in ("method", "function"):
            return None
        ret_name = _declared_return_type_name(member)
        if ret_name is None:
            return None
        nxt = _resolve_return_type_class(
            ret_name, member, local_symbols, imports, global_symbols,
            resolver, sym_by_path_name, imports_by_path,
        )
        if nxt is None:
            return None
        cls = nxt
    return cls


def _lookup_symbol_by_module(
    global_symbols: dict[tuple[str, str], "Symbol"],
    module_name: str,
    symbol_name: str,
    *,
    resolver: "SymbolResolver | None" = None,
) -> "Symbol | None":
    """Look up a symbol with suffix-based module matching.

    When an import says 'from app.crud import X' but the file is registered
    as 'backend.app.crud', exact lookup fails. This function handles such
    cases by trying suffix matching.

    This is a thin wrapper around the shared SymbolResolver. For repeated
    lookups, pass a pre-built resolver for better performance (cached indexes).

    Args:
        global_symbols: Map of (module, name) -> Symbol
        module_name: The module name from the import statement
        symbol_name: The symbol name being imported
        resolver: Optional pre-built SymbolResolver for cached lookups.

    Returns:
        The matching Symbol, or None if not found.
    """
    if resolver is not None:
        result = resolver.lookup(module_name, symbol_name)
        return result.symbol

    # Fallback: use the shared lookup_symbol function (creates new resolver)
    from hypergumbo_core.symbol_resolution import lookup_symbol
    return lookup_symbol(global_symbols, module_name, symbol_name)


# Stdlib I/O constructors whose return value's type we can infer
# from the constructor name alone. Key = the qualified constructor name
# (bare for builtins like ``open``; ``module.attr`` for module constructors
# like ``socket.socket``). Value = the catalog module string the inferred
# receiver's method-call dst will carry, so io-boundary's module-filter path
# disambiguates ``f.read()`` / ``s.send()`` into the right boundary bucket
# instead of the undifferentiated ``external_potential`` bucket (WI-fuvuj).
#
# The file-object value MUST be exactly ``"file"`` — it is coordinated with
# the synthetic ``file`` module in the python.yaml catalog (fs_read read/
# readline/readlines, fs_write write/writelines).
# ``pathlib.Path`` needs BOTH keys because the two call forms enter different
# branches below: ``from pathlib import Path`` arrives as a bare ``ast.Name`` and
# ``import pathlib`` as a dotted ``ast.Attribute``. Both forms are common, so a
# single key would cover only part of the sites while looking complete.
#
# DERIVED FROM THE CATALOGUE, NOT CURATED (INV-linub). Every receiver type
# ``python.yaml`` declares in the ``module`` slot of its ``kind: method``
# primitives becomes mintable, so no method hanging off a catalogued type is
# structurally unreachable and a type added to the YAML is mintable the same
# day. A hand-kept table here would be a second home for the same fact and
# would drift behind the catalogue (``scripts/measure-catalogue-reach.py python``
# measures reach).
#
# DIRECTION: finding-ADDING only. A mintable receiver type exposes taint sources
# and sinks; it could DROP a flow only through a sanitizer (the WI-fasub barrier
# arm, where a ``False`` earns ``sanitized``), and Python's catalogued sanitizers
# are ``cryptography`` members that no catalogued receiver type here owns. The one channel that can
# still cost precision is the standing one: a typed external receiver walks into
# the strip-to-bare-name lookup against the repo's own symbols.
#
# WHY ``io_primitives`` AND NOT ALSO THE TAINT CATALOGUE. The taint catalogue
# names two module strings ``io_primitives`` does not —
# ``cryptography.hazmat.primitives.asymmetric`` and ``...ciphers.aead`` — and
# NEITHER IS A CONSTRUCTIBLE TYPE: their entries carry the class in the NAME slot
# (``AESGCM.decrypt``, ``rsa.generate_private_key``), so the module slot holds a
# module and ``asymmetric(...)`` constructs nothing. Reading that catalogue too
# would therefore add zero usable rows today while requiring a dotted-name-slot
# guard. RE-EVALUATION TRIGGER, so this stays a decision rather than an
# assumption: revisit if a taint entry ever declares a receiver type in the
# module slot with a plain method name beside it.
def _is_declaring_twin(twin: str, public: str) -> bool:
    """``twin`` is where typeshed declares ``public`` (WI-zufis): the same leaf
    in a submodule of ``public``'s module (``sqlite3.dbapi2.Connection`` for
    ``sqlite3.Connection``) or in its ``_``-prefixed twin (``_socket.socket``
    for ``socket.socket``). python.yaml rows the twin with the same
    boundaries, a test (test_typeshed_declaring_keys) holds it so."""
    twin_mod, public_mod = twin.rsplit(".", 1)[0], public.rsplit(".", 1)[0]
    return twin_mod.startswith(public_mod + ".") or twin_mod == "_" + public_mod


def _the_type_its_twins_declare(claimants: list[str]) -> str | None:
    """The one claimant every other claimant of a leaf is a declaring twin of,
    or None. A bare ``socket(...)`` then mints ``socket.socket`` rather than
    being withheld: the twins name the same class (or its stub base) with
    the same rows, so choosing the public one mis-types nothing."""
    for public in claimants:
        if all(c == public or _is_declaring_twin(c, public) for c in claimants):
            return public
    return None


def _derive_external_constructor_types() -> dict[str, str]:
    """``{constructor key: catalog module}`` for every catalogued receiver type.

    Each type yields TWO keys because the two call forms enter different branches
    of :func:`_external_constructor_type`: ``import smtplib`` arrives as a dotted
    ``ast.Attribute`` and ``from smtplib import SMTP`` as a bare ``ast.Name``.

    A leaf name claimed by two distinct types is WITHHELD rather than resolved to
    whichever the iteration reached first — a silently mis-typed receiver mints a
    boundary and a taint sink for the wrong module, which is the fabricated-finding
    direction. ``csv.DictWriter`` and ``defusedcsv.csv.DictWriter`` collide on
    ``DictWriter``, so a bare ``DictWriter(...)`` stays untyped while both dotted
    forms resolve. A colliding type added to the YAML degrades the same way, to
    "unreachable" (safe) instead of "attributed to its namesake" (a false positive
    nobody would look for). The one resolved collision is a type and its own
    declaring twins (:func:`_the_type_its_twins_declare`): one class, one set
    of rows.
    """
    from hypergumbo_core.io_boundary import load_catalog

    types = {
        p.module for p in load_catalog("python").primitives
        if p.kind == "method" and p.module and "." in p.module
    }
    leaves: dict[str, list[str]] = {}
    for type_name in sorted(types):
        leaves.setdefault(type_name.rsplit(".", 1)[1], []).append(type_name)
    derived: dict[str, str] = {}
    for type_name in sorted(types):
        derived[type_name] = type_name
    for leaf, claimants in leaves.items():
        if len(claimants) == 1:
            derived[leaf] = claimants[0]
            continue
        public = _the_type_its_twins_declare(claimants)
        if public is not None:
            derived[leaf] = public
    # NOT catalogue-derived: the synthetic ``file`` module carries no dot and
    # hangs off no constructor name the YAML names, so deriving alone would drop
    # ``open`` and take ``f.read()`` / ``f.write()`` with it.
    derived["open"] = "file"
    return derived


EXTERNAL_CONSTRUCTOR_TYPES = _derive_external_constructor_types()

#: Bare-name rows that are REAL BUILTINS, and therefore still trusted when no import
#: binds them.
#:
#: THE DISTINCTION IS LOAD-BEARING AND IT IS WHY THIS SET EXISTS. Trusting an unbound
#: bare name as "the builtin" holds for ``open``. It does not hold for ``Path``, which
#: is not a builtin — an unbound ``Path`` is a locally defined class, a star-import, or
#: a name from a module the analyzer never read. Trusting it would mint an ``fs_write``
#: boundary and a ``host_fs`` taint SINK for any class in the corpus merely named
#: ``Path``, and constructor names that are also in-repo class names are common. So
#: membership here is the PERMITTING case for the unbound path (default-deny); every
#: other row must be positively bound to the module it claims — "confirmed", not merely
#: "not contradicted" (INV-kipor).
BUILTIN_CONSTRUCTOR_NAMES: frozenset[str] = frozenset({"open"})

#: Every public callable in :mod:`builtins` — the permitting set for EMITTING a
#: bare-name call edge (INV-foluz).
#:
#: WHY THIS IS A SEPARATE SET FROM :data:`BUILTIN_CONSTRUCTOR_NAMES`, WHICH IT
#: STRICTLY CONTAINS. The two answer different questions. This set answers
#: "is this name a real builtin?", which is a fact about the Python LANGUAGE and
#: is exactly what the dst slot asserts when it writes ``module_path="builtins"``.
#: ``BUILTIN_CONSTRUCTOR_NAMES`` answers "may an unbound name be TRUSTED to carry
#: a catalogued receiver TYPE?", which is a fact about the I/O catalogue and stays
#: default-deny for the reason its own docstring gives. Gating emission on the
#: second would make the permitting condition "this builtin is a catalogued I/O
#: primitive", so ``print`` — which holds an ADR-0017 section 4 TERMINATING
#: summary under both ``print`` and ``builtins.print`` — could never be consulted,
#: because no edge would reach ``callees_at``.
#:
#: DERIVED, NOT ENUMERATED. A hand-written list would be a per-name allowlist
#: that each new callee has to be discovered and added to (INV-foluz).
#: :mod:`builtins` is the authority on what a Python builtin is, so the set is
#: read from it.
#:
#: DUNDERS ARE INCLUDED. The dunder callables are ``__build_class__``,
#: ``__loader__`` and ``__import__``, and ``__import__`` is written by hand in
#: real code. Excluded, those would fall through to the residual arm and emit
#: ``python:external:0-0:__import__``, asserting an UNKNOWN external callee for a
#: name the language defines — a sentinel (ADR-0051) standing in for a fact we
#: hold. The other two are compiler hooks nobody writes, so admitting them costs
#: nothing.
#:
#: HONEST LIMIT: this is the RUNNING interpreter's builtins, so a repo analyzed
#: under 3.10 and under 3.13 can differ by the handful of names added between
#: them (``aiter``/``anext`` are the 3.10 examples). That is a real
#: reproducibility seam and it is preferred to a frozen list that goes stale
#: silently.
PY_BUILTIN_CALLABLES: frozenset[str] = frozenset(
    name for name in dir(builtins) if callable(getattr(builtins, name, None))
)

#: Members that RETURN THE RECEIVER'S OWN TYPE, keyed by the exact type string the
#: analyzer puts in a symbol id's module slot. ``__truediv__`` carries the ``/``
#: operator under Python's own name for it, so an operator needs no separate vocabulary.
#:
#: DEFAULT-DENY. Most members of a typed receiver do not return that type:
#: ``read_text`` → ``str``, ``stat`` → ``os.stat_result``, ``exists`` → ``bool``,
#: ``open`` → a file object, ``glob``/``iterdir`` → iterators,
#: ``name``/``stem``/``suffix``/``as_posix`` → ``str``. Propagating by default keeps
#: the receiver's type across such a member (a ``Path`` carried onto a ``str``), which
#: mints false boundaries and false taint sinks, ``database`` and ``network`` ones
#: included; most propagations past the first hop are wrong or unverifiable. Enumerating
#: the PERMITTING case is also the standing default-deny rule: a table of blockers
#: fails open the moment the stdlib grows a member.
#:
#: KEYED BY EXACT TYPE STRING, looked up with ``dict``/``in`` and never through
#: :func:`io_boundary._module_matches`. That predicate is permissive by design — it accepts
#: an unqualified reference as a component suffix, so it treats a vendored
#: ``mylib.pathlib.Path`` as the real one and mints an ``fs_write`` boundary plus a
#: ``host_fs`` taint sink for a third-party class that merely shares a name.
#:
#: THE CONCEPT'S HOME IS ``FileAnalysis.method_return_types`` (INV-dihos / WI-kuroj), the
#: language-neutral return-type registry Go and Rust populate from parsed signatures.
#: The stdlib types here ship no source for Pass 1 to parse, so the table is derived from
#: the ``library_signatures`` catalogue, which states the same fact in the same shape
#: (qualified member → returned type).
def _derive_type_preserving_members() -> dict[str, frozenset[str]]:
    """Owner -> the members that return the owner's OWN type.

    The fact is DERIVED from the ``library_signatures`` catalogue rather than
    stated twice: a member whose declared return type IS its owner preserves
    the type. Deriving beats enumerating -- the same argument
    :func:`_derive_external_constructor_types` makes. The propagation rule in
    :func:`_preserved_receiver_type` is separate, because WIDENING which
    receivers carry a type must not widen which members preserve it (WI-lalot).
    """
    from hypergumbo_core.library_signatures import load_library_signatures

    out: dict[str, set[str]] = {}
    for key, ret in load_library_signatures("python").items():
        owner, _, member = key.rpartition(".")
        if owner and ret == owner:
            out.setdefault(owner, set()).add(member)
    return {owner: frozenset(members) for owner, members in out.items()}


TYPE_PRESERVING_MEMBERS: dict[str, frozenset[str]] = _derive_type_preserving_members()

# Django ORM database-I/O visibility (WI-sozoj). Untyped, Django's ORM I/O is
# invisible to the io-boundary detector because it arrives as bare method calls
# the catalog correctly refuses (INV-tapat/INV-maluk): ``.save()``/``.filter()``/
# ``.get()`` on a receiver hypergumbo cannot type; matching them by short name
# would false-positive on every ``dict.get()``/``.save()`` in the corpus. We make
# it visible the SANCTIONED way — TYPE the receiver via a framework-syntax marker
# and emit a ``django.db.models``-module-qualified dst, so io-boundary's
# module-filter path (never the short-name gate) classifies each method as
# db_read/db_write via the python.yaml catalog. The producer supplies module
# IDENTITY; the catalog does the CLASSIFICATION (the WI-fuvuj division, and the
# receiver-type-inference route python.yaml's WI-harin note reserves for this). Framework-SYNTAX recognition in the analyzer, like the Django
# route/signal extraction below — NOT dispatch modelling (that stays in the
# django_orm_dispatch linker, whose orthogonal concern is dispatches_to
# reachability, not io classification).
#
# Two type-verifying markers, each bounded to a closed method set so a non-Django
# homonym stays invisible rather than mis-tagged:
#   * ``<Model>.objects.<method>()`` — the Manager/QuerySet query API. ``.objects``
#     is Django's Manager-descriptor convention; the chained receiver emits no
#     edge otherwise. Catches reads (get/exists/count/...), the lazy
#     combinators (filter/all/order_by/... -- ``db_compose``: composed, not
#     read, WI-fasap) AND Manager-position writes (create/bulk_create/update/...).
#   * ``self.save()``/``self.delete()`` in a class that DIRECTLY extends
#     ``models.Model`` — the ORM instance-write surface.
# The read/write split lives in the catalog (python.yaml keyed on method name);
# the producer only needs the recognition set. Beyond those two markers:
#   * The CHAINED hop -- ``Order.objects.filter(...).exists()``,
#     ``qs = Order.objects.filter(...); qs.delete()`` -- is typed: the result of
#     a QuerySet-returning member on the ``.objects`` root carries this module
#     (see ``_preserved_receiver_type`` and the django rows in
#     ``library_signatures/python.yaml``; INV-mumov).
#   * The REVERSE-RELATION manager (``order.payments.create()``,
#     ``event.sponsors.add(s)``, ``self.seat_set``) and a class-level manager
#     under another name (a soft-delete ``Checkin.all.filter()``) are typed
#     through :class:`DjangoRelationIndex`, a project-wide index of relation
#     declarations consulted by the same two consumers the ``.objects`` marker
#     has; it also binds ``x = <manager>.get(...)`` to the model instance it
#     returns (WI-gulaz).
#   * The INSTANCE WRITE is typed wherever the relation index resolves the
#     receiver to a model -- ``self`` in a class that is a model TRANSITIVELY,
#     a local bound from a manager or a constructor, an annotated parameter
#     (WI-gamas).
#   * ``super().save()`` / ``super().delete()`` inside an override is typed,
#     because that is where the write lands when a model overrides ``save``:
#     a typed ``save`` call resolves to the project override, and the override
#     calls ``super().save()`` (WI-sihoh). It puts a taint SINK inside a model method, which is sound
#     only because the ADR-0017 walk does not reach a method from a function
#     that merely MENTIONS its class by crossing a ``dispatches_to`` edge
#     (INV-putug).
#   * Fields assigned in a test's ``setUp`` are typed
#     (``_collect_django_setup_fields``, WI-zamud).
# Still deferred (a different need -- instance/return-type inference):
# SQLAlchemy ``Session.*`` and the loop variable of a ``for`` over a
# QuerySet.
DJANGO_ORM_MODULE = "django.db.models"
DJANGO_ORM_MANAGER_METHODS = frozenset({
    # reads (db_read) and lazy combinators (db_compose, WI-fasap) -- the
    # overlay decides which is which; the producer only recognises the marker
    "all", "filter", "exclude", "get", "count", "exists", "first", "last",
    "values", "values_list", "annotate", "aggregate", "order_by", "distinct",
    "none", "iterator", "earliest", "latest", "in_bulk",
    "select_related", "prefetch_related",
    # writes (classified db_write in python.yaml)
    "create", "bulk_create", "update", "bulk_update", "delete",
    "get_or_create", "update_or_create",
})
DJANGO_ORM_INSTANCE_WRITE_METHODS = frozenset({"save", "delete"})
# The RelatedManager's OWN write surface --
# ``order.items.add(item)`` / ``.remove(item)`` / ``.clear()`` / ``.set([...])``
# on a reverse-FK or many-to-many manager. Not a Manager method: ``.objects``
# has no ``add``, so the set is recognised only at a root the relation index
# owns (``_DjangoReceiverOracle.manager_root`` == ``"related"``). Rowed
# ``db_write`` in the overlay; a parity test pins the two so a hand-restated
# set cannot drift (WI-gulaz, INV-mumov).
DJANGO_RELATED_MANAGER_WRITE_METHODS = frozenset({"add", "remove", "clear", "set"})
# The manager members that return ONE MODEL INSTANCE -- the binding site of
# ``x = Order.objects.get(...)`` / ``x = order.payments.create(...)``. They
# are absent from the signature table because the instance is a PROJECT class
# and carries no module; the relation index gives that class a consumer (its
# accessors), so the walker binds ``var_types[x]`` to it.
# The tuple-returning pair binds through the first element of an UNPACKING
# target only (``obj, created = ...get_or_create(...)``).
DJANGO_ORM_INSTANCE_RETURNING_METHODS = frozenset({
    "get", "create", "first", "last", "earliest", "latest",
})
DJANGO_ORM_INSTANCE_TUPLE_METHODS = frozenset({"get_or_create", "update_or_create"})
# The relation-field constructors the index reads, by the dotted path the
# file's imports bind the callee to (``models.ForeignKey`` under
# ``from django.db import models``; the bare or aliased forms resolve to the
# same string). ``fk`` and ``o2o`` type the FORWARD field as an instance of
# the target; ``fk`` and ``m2m`` declare a manager on the target under
# ``related_name`` (or Django's default ``<model>_set``); ``m2m`` is a manager
# on the declaring side too. An ``o2o`` reverse accessor is an INSTANCE, not a
# manager, and is deliberately not registered here.
DJANGO_RELATION_CONSTRUCTORS: dict[str, str] = {
    "ForeignKey": "fk", "OneToOneField": "o2o", "ManyToManyField": "m2m",
}
DJANGO_RELATION_FIELD_OWNERS = frozenset({
    "django.db.models", "django.db.models.fields.related",
})
# The builtins that EVALUATE a lazy QuerySet by
# iterating it. A QuerySet reads nothing when it is composed (``filter`` /
# ``order_by`` / ``all`` -- ADR-0049's "Lazy / unexecuted" row) and reads when
# it is evaluated: a ``for`` over it, a comprehension, an index subscript, or one
# of these materialising builtins. Each such site emits a ``calls`` edge to
# ``django.db.models.__iter__`` (``__aiter__`` for the async forms,
# ``__getitem__`` for an index) so the read has a CALL SITE the catalogue can
# row under ``db_read``. Without it the read would be an IMPLICIT ``__iter__``
# with no call site to catalogue; this represented crossing is what ADR-0049
# ruling 3 requires for the combinators to sit under ``db_compose`` (WI-fasap).
# Only the FIRST positional argument is typed, and the name must still be the
# builtin (INV-kipor: a rebound or imported ``list`` is refused). Scalar
# consumers (``len``, ``bool``, ``any``, ``sum``) are deliberately absent: they
# return a count or a truth value, the branch-condition shape measurement 0001's
# tie-break excludes, and ``count()`` / ``exists()`` already carry it where a
# program spells it as a call.
DJANGO_ORM_EVALUATING_BUILTINS = frozenset({
    "list", "tuple", "set", "frozenset", "sorted", "dict", "enumerate",
})
# DIRECT ``models.Model`` bases only, dotted form only — the unambiguous Django
# idiom (``class Order(models.Model)``). A transitive base or a bare ``Model``
# degrades to invisible (INV-tapat precision-safe: a missed ORM write, never a
# mis-tagged non-ORM call).
DJANGO_MODEL_BASES = frozenset({"models.Model", "django.db.models.Model"})

# Django URL pattern functions (call-based routing)
# These emit UsageContext records for YAML pattern matching
DJANGO_URL_FUNCTIONS = {"path", "re_path", "url"}

# Flask/FastAPI call-based URL routing functions.
# Flask's add_url_rule() is the call-based alternative to @app.route().
# FastAPI's add_api_route() registers routes programmatically instead of
# using @router.get() decorators.  Both take a path string as the first
# argument and a handler function as a subsequent argument.
# Flask-RESTful's add_resource() takes the resource class as the first
# argument and URL path(s) as subsequent arguments.
FLASK_URL_FUNCTIONS = {"add_url_rule", "add_api_route", "add_resource"}

# Starlette routing classes. Unlike Flask's call-based functions,
# Starlette's Route(...) and WebSocketRoute(...) are bare constructor calls,
# not method calls on an app or router. We require import-scoped matching
# (the name must be imported from starlette.routing) to avoid false positives
# from any other Route class a repo defines locally.
STARLETTE_ROUTE_FUNCTIONS = {"Route", "WebSocketRoute"}
_STARLETTE_ROUTING_MODULE = "starlette.routing"


def _ast_value_to_python(node: ast.expr) -> str | int | float | bool | list | dict | None:
    """Convert an AST expression to a Python value representation.

    For simple literals, returns the actual value.
    For complex expressions (names, calls, etc.), returns string representation.
    """
    if isinstance(node, ast.Constant):
        # Handle non-JSON-serializable constants
        if node.value is ...:
            return "..."
        if isinstance(node.value, complex):
            return str(node.value)  # "1+2j" format
        if isinstance(node.value, bytes):
            return repr(node.value)  # "b'...'" format
        return node.value
    elif isinstance(node, ast.Name):
        # Variable reference - return name as string
        return node.id
    elif isinstance(node, ast.List):
        return [_ast_value_to_python(elt) for elt in node.elts]
    elif isinstance(node, ast.Tuple):
        return [_ast_value_to_python(elt) for elt in node.elts]
    elif isinstance(node, ast.Dict):
        result = {}
        for k, v in zip(node.keys, node.values, strict=True):
            if k is not None:
                key = _ast_value_to_python(k)
                if isinstance(key, str):
                    result[key] = _ast_value_to_python(v)
        return result
    elif isinstance(node, ast.Attribute):
        # e.g., SomeClass.field -> "SomeClass.field"
        return _format_annotation(node)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        # Negative number
        val = _ast_value_to_python(node.operand)
        if isinstance(val, (int, float)):
            return -val
        return f"-{val}"  # pragma: no cover - defensive for non-numeric negation
    elif isinstance(node, ast.Call):
        # Function call as decorator arg, e.g., _add_static_prefix("/health").
        # If the first positional argument is a resolvable literal, return it.
        # This handles wrapper patterns common in Flask/FastAPI where a helper
        # function wraps a route path string.
        if node.args:
            first_arg = _ast_value_to_python(node.args[0])
            if isinstance(first_arg, str) and first_arg != "<complex>":
                return first_arg
        # Fall through to string representation
        return _format_annotation(node) or "<complex>"  # pragma: no cover
    elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        # Complex number literal like 1+2j or 1-2j
        left = _ast_value_to_python(node.left)
        right = _ast_value_to_python(node.right)
        # Check if this looks like a complex number (real +/- imaginary)
        if isinstance(left, (int, float)) and isinstance(right, str) and right.endswith("j"):
            op = "+" if isinstance(node.op, ast.Add) else "-"
            return f"({left}{op}{right})"
        # Fall through to string representation for other BinOps
        return _format_annotation(node) or "<binop>"  # pragma: no cover
    else:
        # Complex expression - return string representation
        return _format_annotation(node) or "<complex>"  # pragma: no cover


def _extract_decorator_info(dec: ast.expr) -> dict[str, object]:
    """Extract full decorator information including arguments.

    Returns a dict with:
        name: Decorator name (e.g., "app.get", "dataclass")
        args: List of positional arguments
        kwargs: Dict of keyword arguments
    """
    name = ""
    args: list[object] = []
    kwargs: dict[str, object] = {}

    # The name is the decorator's whole head (the callee of a call), written
    # with its holes filled: ``@a().b`` is ``a().b``, not its tail ``.b``,
    # and ``@registry[0]`` is ``registry[0]`` (WI-bosor). A plain or dotted
    # name is written as it reads. Not a stable-id input: the id hashes
    # ``_extract_py_decorator_names``.
    head = dec.func if isinstance(dec, ast.Call) else dec
    name = _format_annotation(head, fill_holes=True)
    if isinstance(dec, ast.Call):
        # Extract positional arguments
        for arg in dec.args:
            args.append(_ast_value_to_python(arg))

        # Extract keyword arguments
        for kw in dec.keywords:
            if kw.arg is not None:  # Skip **kwargs unpacking
                kwargs[kw.arg] = _ast_value_to_python(kw.value)

    return {"name": name, "args": args, "kwargs": kwargs}


def _base_class_names(bases: list[ast.expr]) -> list[str]:
    """A class's ``meta["base_classes"]``: each base that NAMES a class, a
    dotted name (``Base``, ``pkg.mod.Base``), subscripted or not
    (``Generic[T]``), written with the holes of its subscript filled
    (``Generic[Callable[[int], None]]``, WI-bosor).

    A base whose head is not a dotted name -- a call
    (``namedtuple("P", "x y")``), a starred list (``*bases``), an attribute
    of a call (``make().Inner``) -- names no class: it is left out rather
    than written as ``""``, a base named nothing (history: WI-pusan). Every
    consumer of the list (the inheritance passes, framework rules on a base
    or a parent base) reads its entries as class names."""
    names: list[str] = []
    for base in bases:
        head = base.value if isinstance(base, ast.Subscript) else base
        if _dotted_parts(head) is not None:
            names.append(_format_annotation(base, fill_holes=True))
    return names


def _class_body_defs(cls: ast.ClassDef) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The ``def`` statements of a class body's own scope, in source order:
    its direct items and those under a compound statement of the body (the
    arms of an ``if`` / ``try`` / ``match``, a ``with``, a loop's body and
    ``else``). Each binds a name in the class namespace, as a direct
    ``def`` does, so each is a method of the class; reading the direct items
    alone would emit one under ``if`` / ``try`` as a file-owned ``function``
    with a bare name (history: WI-sinoz-mafid). A nested ``class`` and a
    ``def``'s own body are other scopes and are not entered."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    def walk(nodes: Iterable[ast.AST]) -> None:
        for stmt in nodes:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append(stmt)
            elif not isinstance(stmt, ast.ClassDef):
                walk(
                    child for child in ast.iter_child_nodes(stmt)
                    if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case))
                )

    walk(cls.body)
    return found


def _extract_parameters_info(
    args: ast.arguments, exclude_self: bool = False
) -> list[dict[str, object]]:
    """Extract structured parameter information from function arguments.

    Args:
        args: AST arguments node
        exclude_self: If True, skip 'self' and 'cls' parameters

    Returns:
        List of dicts with name, type, and default keys
    """
    params: list[dict[str, object]] = []
    defaults_offset = len(args.args) - len(args.defaults)

    for i, arg in enumerate(args.args):
        if exclude_self and i == 0 and arg.arg in ("self", "cls"):
            continue
        has_default = i >= defaults_offset
        type_str = _display_annotation(arg.annotation) if arg.annotation else None
        params.append({
            "name": arg.arg,
            "type": type_str if type_str else None,
            "default": has_default,
        })

    # Handle *args
    if args.vararg:
        type_str = _display_annotation(args.vararg.annotation) if args.vararg.annotation else None
        params.append({
            "name": f"*{args.vararg.arg}",
            "type": type_str if type_str else None,
            "default": False,
        })

    # Handle **kwargs
    if args.kwarg:
        type_str = _display_annotation(args.kwarg.annotation) if args.kwarg.annotation else None
        params.append({
            "name": f"**{args.kwarg.arg}",
            "type": type_str if type_str else None,
            "default": False,
        })

    return params


def _format_annotation(node: ast.expr, fill_holes: bool = False) -> str:
    """Format a type annotation node to a readable string.

    Six node kinds have a case: Name, Constant (``repr``, so ``...`` reads
    ``Ellipsis``), Subscript, Tuple (its elements comma-joined, no parens),
    ``X | Y`` and Attribute. Any other kind -- a list (``Callable[[int],
    None]``), a unary minus (``Literal[-1]``), a call (``Annotated[int,
    f()]``), a starred name, a slice, a lambda, a dict or set, an f-string,
    a conditional, any other operator -- is a HOLE.

    ``fill_holes=False`` (the default) writes a hole as ``""``. Its one
    caller is a decorator-argument value (``_ast_value_to_python``), which
    reads the empty result as "not a plain value" and writes a placeholder
    (``<complex>``). Base classes and decorator names are written with
    ``fill_holes=True`` (``_base_class_names``, ``_extract_decorator_info``;
    WI-bosor).

    ``fill_holes=True`` writes the hole's whole sub-tree with ``ast.unparse``
    and keeps the six cases everywhere else. This is the text hashed into a
    function's ``stable_id`` (``_format_function_signature``'s default call):
    an annotation with no hole renders by the six cases alone, and two
    annotations that differ only inside a hole render differently.
    """
    if isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Constant):
        return repr(node.value)
    elif isinstance(node, ast.Subscript):
        # e.g., List[int], Dict[str, int]
        base = _format_annotation(node.value, fill_holes)
        slice_val = _format_annotation(node.slice, fill_holes)
        return f"{base}[{slice_val}]"
    elif isinstance(node, ast.Tuple):
        # e.g., (int, str) for Dict keys
        elts = [_format_annotation(e, fill_holes) for e in node.elts]
        return ", ".join(elts)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        # Union types: X | Y
        left = _format_annotation(node.left, fill_holes)
        right = _format_annotation(node.right, fill_holes)
        return f"{left} | {right}"
    elif isinstance(node, ast.Attribute):
        # e.g., typing.Optional
        value = _format_annotation(node.value, fill_holes)
        return f"{value}.{node.attr}"
    elif fill_holes:
        return ast.unparse(node)
    else:
        return ""


def _display_annotation(node: ast.expr) -> str:
    """A type annotation as the source wrote it, for display and metadata.

    ``ast.unparse`` writes every node a valid tree can hold, so the text has
    no holes. :func:`_format_annotation` has a case for six node kinds and,
    without ``fill_holes``, returns ``""`` for the rest, which would print
    ``Callable[[int], None]`` as ``Callable[, None]``, ``Literal[-1, 1]`` as
    ``Literal[, 1]`` and ``Annotated[int, Field(gt=0)]`` as
    ``Annotated[int, ]``, in the displayed signature and in
    ``meta["parameters"]`` alike.

    The signature hashed into a function's ``stable_id`` does not come from
    here: it keeps the six-case rendering, with its holes filled
    (``_format_annotation(..., fill_holes=True)``), because a change to the
    hashed text moves the identity of every function it touches (a
    stable-id scheme bump). Everything a reader or a consumer sees comes
    from here.
    """
    return ast.unparse(node)


def _format_arg(arg: ast.arg, display: bool = False) -> str:
    """Format a single function argument (``display``: see
    :func:`_display_annotation`)."""
    result = arg.arg
    if arg.annotation:
        ann = (_display_annotation(arg.annotation) if display
               else _format_annotation(arg.annotation, fill_holes=True))
        if ann:
            result += f": {ann}"
    return result


# The DISPLAY Symbol.signature uses real default values and this generous
# cap; the stable_id / typed-normalize input keeps the "=…" default form and
# is never cut (WI-gikif).
_DISPLAY_SIGNATURE_MAX_LEN = 240


def _format_default(node: ast.expr, max_len: int = 32) -> str:
    """Render a parameter default value for the DISPLAY signature (WI-hopiz).

    Unparses the default expression so a consumer sees the real value (``50``,
    ``'hello'``, ``None``) instead of a bare ``…``, bounded to ``max_len`` so a
    pathological default (a big dict / lambda) cannot blow up the line; an
    over-long or unparseable default falls back to ``…``.
    """
    try:
        rendered = ast.unparse(node)
    except Exception:  # pragma: no cover - defensive; unparse is total on valid AST
        return "…"
    return rendered if len(rendered) <= max_len else "…"


def _format_function_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    max_len: int = _DISPLAY_SIGNATURE_MAX_LEN,
    render_defaults: bool = False,
) -> str:
    """Format a function signature from an AST node.

    Serves two callers with opposite needs (WI-hopiz):

    * **stable_id / typed-normalize input** — the default call
      (``render_defaults=False``). Its output feeds ``normalize_python_signature``
      → ``make_typed_stable_id``, so it MUST stay byte-stable: any change here
      churns Python identities. Defaults render as a bare ``=…``; the text is
      never cut, whatever ``max_len`` says: a cut drops the closing paren,
      so the def falls to the untyped stable_id, where two long
      ``@overload`` stubs tie (WI-gikif). Annotations are the six-case
      rendering with holes filled (``_format_annotation(...,
      fill_holes=True)``); the ``/`` and bare ``*`` markers are written, and
      ``*args`` / ``**kwargs`` with their annotations (WI-gikif).
    * **display ``Symbol.signature``** — called with ``render_defaults=True`` and
      a wide ``max_len``. Renders real default values and, when still over
      length, truncates the parameter list while PRESERVING the return type
      instead of a blind mid-content cut.

    Args:
        node: AST FunctionDef or AsyncFunctionDef node.
        max_len: Maximum length of the DISPLAY signature (the hashed text is
            not cut).
        render_defaults: When True, unparse real default values (display mode).

    Returns:
        Formatted signature string like ``"(x: int, y: str='a') -> bool"``.
    """
    args = node.args
    all_args: list[str] = []

    # Positional-only args (before /). The hashed text writes the ``/``
    # marker (WI-gikif): ``f(a, /, b)`` and ``f(a, b)`` are two callables.
    for arg in args.posonlyargs:
        all_args.append(_format_arg(arg, display=render_defaults))
    if args.posonlyargs and not render_defaults:
        all_args.append("/")

    # Regular args
    for i, arg in enumerate(args.args):
        arg_str = _format_arg(arg, display=render_defaults)
        # Check for default value
        num_defaults = len(args.defaults)
        num_args = len(args.args)
        default_idx = i - (num_args - num_defaults)
        if 0 <= default_idx < num_defaults:
            arg_str += (
                "=" + _format_default(args.defaults[default_idx])
                if render_defaults
                else "=…"
            )
        all_args.append(arg_str)

    # *args. The hashed text writes its annotation (``*args: int``) and,
    # without one, the bare ``*`` that opens keyword-only parameters
    # (WI-gikif).
    if args.vararg:
        all_args.append(
            "*" + _format_arg(args.vararg) if not render_defaults
            else f"*{args.vararg.arg}"
        )
    elif args.kwonlyargs and not render_defaults:
        all_args.append("*")

    # Keyword-only args
    for i, arg in enumerate(args.kwonlyargs):
        arg_str = _format_arg(arg, display=render_defaults)
        if i < len(args.kw_defaults) and args.kw_defaults[i] is not None:
            arg_str += (
                "=" + _format_default(args.kw_defaults[i])
                if render_defaults
                else "=…"
            )
        all_args.append(arg_str)

    # **kwargs (annotated in the hashed text, as ``*args``)
    if args.kwarg:
        all_args.append(
            "**" + _format_arg(args.kwarg) if not render_defaults
            else f"**{args.kwarg.arg}"
        )

    args_str = "(" + ", ".join(all_args) + ")"

    # Add return type annotation if present
    ret_str = ""
    if node.returns:
        ret_type = (_display_annotation(node.returns) if render_defaults
                    else _format_annotation(node.returns, fill_holes=True))
        if ret_type:
            ret_str = f" -> {ret_type}"
    sig = args_str + ret_str

    # Display mode only: over ``max_len``, keep the return type and mark the
    # elision (WI-hopiz). The hashed text is never cut (WI-gikif): a cut
    # drops the closing paren, so the signature does not normalize and the
    # def falls to the untyped tier, where two long ``@overload`` stubs tie.
    if render_defaults and len(sig) > max_len:
        keep = max(max_len - len(ret_str) - 2, 1)
        sig = args_str[:keep] + "…)" + ret_str

    return sig


def _has_module_level_code(tree: ast.Module) -> bool:
    """Check if a module has executable code at module level.

    Returns True if the module has statements that aren't just imports,
    function/class definitions, or docstrings. These files need a <module>
    pseudo-node so module-level code has an enclosing scope for edges.

    Examples of module-level code:
    - producer.produce(topic, value)  # Function calls
    - config = load_config()          # Assignments
    - if __name__ == '__main__': ...  # Control flow
    """
    for i, node in enumerate(tree.body):
        # Skip docstrings (first constant string expression)
        if i == 0 and isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue

        # Skip imports
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue

        # Skip function/class definitions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue

        # Skip pass statements
        if isinstance(node, ast.Pass):
            continue

        # Skip type aliases and annotations
        if isinstance(node, ast.AnnAssign):
            continue

        # Any other statement is executable module-level code
        return True

    return False


def _get_file_end_line(source: str) -> int:
    """Get the last line number of a source file."""
    return len(source.splitlines())


def _has_main_guard(tree: ast.Module) -> bool:
    """Check if a module has the `if __name__ == "__main__":` pattern.

    This is a structural entry point indicator for Python scripts.
    The pattern indicates the file is designed to be run as a script.

    Handles both:
    - if __name__ == "__main__":  (standard)
    - if "__main__" == __name__:  (reversed)
    - Single and double quotes

    Returns:
        True if the main guard pattern is detected, False otherwise.
    """
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue

        test = node.test
        if not isinstance(test, ast.Compare):
            continue

        # Check for: __name__ == "__main__"
        if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
            continue

        left = test.left
        comparators = test.comparators

        if len(comparators) != 1:  # pragma: no cover - defensive: len(ops) == len(comparators) in valid AST
            continue

        right = comparators[0]

        # Pattern 1: __name__ == "__main__"
        if (isinstance(left, ast.Name) and left.id == "__name__" and
                isinstance(right, ast.Constant) and right.value == "__main__"):
            return True

        # Pattern 2: "__main__" == __name__
        if (isinstance(left, ast.Constant) and left.value == "__main__" and
                isinstance(right, ast.Name) and right.id == "__name__"):
            return True

    return False


def _extract_django_usage_contexts(
    tree: ast.Module,
    file_path: str,
    symbol_by_name: dict[str, Symbol],
    local_constants: dict[str, str] | None = None,
    imports: dict[str, tuple[str, str]] | None = None,
    repo_root: Path | None = None,
    scopes_at: _ScopesAt | None = None,
    deferred: _DeferredRefs | None = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Django URL patterns.

    Creates UsageContext records that capture how view functions are used
    in path(), re_path(), url() calls. These are matched against YAML
    patterns in the enrichment phase.

    When ``local_constants`` and ``imports`` are provided, resolves
    dynamic route paths built from string concatenation or module-level
    constants (e.g., ``path(BASE + "/users/", view)``).

    Args:
        tree: The parsed AST module
        file_path: Path to the source file
        symbol_by_name: Lookup table for symbols defined in this file
        local_constants: Module-level string constant assignments
        imports: Imported names for cross-file constant resolution
        repo_root: Repository root for cross-file constant resolution
        scopes_at: The function scopes enclosing a registration, for the
            view reference (:func:`_resolve_local_ref`); ``None`` resolves
            every reference at module level.

    Returns:
        List of UsageContext records for Django URL patterns.
    """
    contexts: list[UsageContext] = []

    for node in walk_module(tree):
        if not isinstance(node, ast.Call):
            continue

        # Check if it's a Django URL function call
        func_name = None
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            func_name = node.func.attr

        if func_name not in DJANGO_URL_FUNCTIONS:
            continue

        # Extract the URL pattern from the first argument
        if not node.args:  # pragma: no cover
            continue

        first_arg = node.args[0]
        route_path = _resolve_string_expr(
            first_arg,
            local_constants or {},
            imports,
            repo_root,
        )
        if route_path is None:
            if isinstance(first_arg, ast.JoinedStr):  # pragma: no cover
                continue  # Skip dynamic patterns (f-strings)
            continue  # pragma: no cover - unsupported pattern type

        # Extract view reference from second argument
        view_ref = None
        view_name = None
        view_expr: ast.expr | None = None
        is_class_based = False
        if len(node.args) >= 2:
            second_arg = node.args[1]
            if isinstance(second_arg, ast.Attribute):
                # views.user_list -> a view of this file only when the chain
                # is rooted at one of its classes (Views.user_list)
                view_name = second_arg.attr
                view_expr = second_arg
            elif isinstance(second_arg, ast.Name):
                # user_list -> check if it's defined locally
                view_name = second_arg.id
                view_expr = second_arg
            elif isinstance(second_arg, ast.Call):
                # views.LoginView.as_view() -> "LoginView"
                # TemplateView.as_view(template_name='...') -> "TemplateView"
                call_func = second_arg.func
                if isinstance(call_func, ast.Attribute) and call_func.attr == "as_view":
                    is_class_based = True
                    # Extract the class name from the as_view() call
                    if isinstance(call_func.value, ast.Attribute):
                        # views.LoginView.as_view() -> LoginView. A class of
                        # this file only when the whole chain walks to one
                        # (Outer.LoginView), never by its last segment.
                        view_name = call_func.value.attr
                    elif isinstance(call_func.value, ast.Name):
                        # LoginView.as_view() -> LoginView
                        view_name = call_func.value.id
                    if view_name is not None:
                        view_expr = call_func.value
        if view_expr is not None:
            view_ref = _local_ref_id(view_expr, node, symbol_by_name, scopes_at)

        # Build metadata with args info
        args_values = []
        for arg in node.args:
            if isinstance(arg, ast.Constant):
                args_values.append(arg.value)
            elif isinstance(arg, ast.Name):
                args_values.append(arg.id)
            elif isinstance(arg, ast.Attribute):
                # views.func -> "views.func"
                parts = []
                current: ast.expr = arg
                while isinstance(current, ast.Attribute):
                    parts.append(current.attr)
                    current = current.value
                if isinstance(current, ast.Name):
                    parts.append(current.id)
                args_values.append(".".join(reversed(parts)))
            else:  # pragma: no cover
                args_values.append("<expr>")

        # Normalize route path - ensure it starts with /
        normalized_path = route_path if route_path.startswith("/") else f"/{route_path}"

        span = Span(
            start_line=node.lineno,
            end_line=getattr(node, "end_lineno", node.lineno),
            start_col=getattr(node, "col_offset", 0),
            end_col=getattr(node, "end_col_offset", 0),
        )

        ctx = UsageContext.create(
            kind="call",
            context_name=func_name,
            position="args[1]",
            path=file_path,
            span=span,
            symbol_ref=view_ref,
            metadata={
                "args": args_values,
                "route_path": normalized_path,
                "view_name": view_name,
                "is_class_based_view": is_class_based,
            },
        )
        contexts.append(ctx)
        _defer_route_ref(deferred, ctx, view_expr)

    return contexts


def _collect_module_constants(
    tree: ast.Module,
    repo_root: Path | None = None,
    file_path: Path | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Collect module-level string constants and import mappings from an AST.

    Scans top-level assignments of the form ``NAME = "literal"`` and
    ``from mod import NAME`` to build lookup tables for constant propagation.
    Relative imports are resolved using ``file_path`` and ``repo_root``.

    Used by ``_scan_router_prefixes`` for APIRouter prefix resolution and
    by route path extraction for dynamic route resolution (e.g.,
    ``path(BASE + "/users/", view)``).

    Args:
        tree: The parsed AST module.
        repo_root: Repository root for resolving relative imports.
        file_path: Path to the source file (for relative import resolution).

    Returns:
        Tuple of (local_constants, imports) where local_constants maps
        variable names to string values and imports maps local names to
        (module_path, original_name) tuples.
    """
    local_constants: dict[str, str] = {}
    for node in ast.iter_child_nodes(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            local_constants[node.targets[0].id] = node.value.value

    imports: dict[str, tuple[str, str]] = {}
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            module_path = node.module
            if node.level > 0 and file_path is not None:
                pkg_base = file_path.parent
                for _ in range(node.level - 1):
                    pkg_base = pkg_base.parent
                resolved = pkg_base / Path(*node.module.split("."))
                if repo_root is not None:
                    try:
                        rel = resolved.relative_to(repo_root)
                        module_path = ".".join(rel.parts)
                    except ValueError:  # pragma: no cover
                        pass
            for alias in node.names:
                local_name = alias.asname or alias.name
                imports[local_name] = (module_path, alias.name)

    return local_constants, imports


def _scan_router_prefixes(
    tree: ast.Module,
    repo_root: Path | None,
    file_path: Path | None = None,
) -> dict[str, str]:
    """Scan for FastAPI APIRouter(prefix=X) assignments and resolve prefixes.

    Finds assignments like ``v2_router = APIRouter(prefix="/v2")`` and builds
    a mapping from variable name to prefix string.  Handles three cases:

    1. Literal string: ``APIRouter(prefix="/v2")``
    2. Same-file constant: ``PREFIX = "/v2"; APIRouter(prefix=PREFIX)``
    3. Imported constant: ``from pkg.constants import PREFIX; APIRouter(prefix=PREFIX)``
       (requires ``repo_root`` and ``file_path`` to resolve relative imports)

    Args:
        tree: The parsed AST module.
        repo_root: Repository root for finding imported modules.
        file_path: Path to the source file (for resolving relative imports).

    Returns:
        Dict mapping variable name (e.g. "v2_router") to prefix string (e.g. "/v2").
    """
    local_constants, imports = _collect_module_constants(tree, repo_root, file_path)

    prefixes: dict[str, str] = {}

    for node in walk_module(tree):
        # Match: var = APIRouter(prefix=X)
        if not isinstance(node, ast.Assign):
            continue
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        if not isinstance(node.value, ast.Call):
            continue
        # Check the call is APIRouter(...)
        call = node.value
        func_name = None
        if isinstance(call.func, ast.Name):
            func_name = call.func.id
        elif isinstance(call.func, ast.Attribute):
            func_name = call.func.attr
        if func_name != "APIRouter":
            continue

        # Extract prefix= keyword argument
        prefix_value: str | None = None
        for kw in call.keywords:
            if kw.arg != "prefix":
                continue
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                # Case 1: literal string
                prefix_value = kw.value.value
            elif isinstance(kw.value, ast.Name):
                const_name = kw.value.id
                # Case 2: same-file constant
                if const_name in local_constants:
                    prefix_value = local_constants[const_name]
                # Case 3: imported constant
                elif const_name in imports and repo_root is not None:
                    prefix_value = _resolve_imported_string_constant(
                        imports[const_name], repo_root
                    )
            break

        if prefix_value is not None:
            var_name = node.targets[0].id
            prefixes[var_name] = prefix_value

    return prefixes


def _scan_receiver_makers(tree: ast.Module) -> dict[str, str]:
    """What made each module-level name a decorator can be a method of.

    ``users_app = typer.Typer()`` -> ``typer.Typer``; a function decorated
    ``@click.group()`` -> ``click.group``; one decorated ``@cli.group()``
    under that -> ``click.group.group``; ``user_type = ObjectType("User")``
    after ``from ariadne import ObjectType`` -> ``ariadne.ObjectType``. The
    maker is spelled through the import that binds its root (an alias is
    undone, a from-import is expanded) or through an earlier name of this
    table, in source order; a maker rooted elsewhere (a class of the file,
    an unbound name) gives no entry. A def's maker is its first decorator
    that has one.
    """
    imported = dict(_py_import_bindings(tree))
    makers: dict[str, str] = {}

    def spelled(expr: ast.expr) -> str | None:
        parts = _dotted_parts(expr.func if isinstance(expr, ast.Call) else expr)
        if parts is None:
            return None
        if parts[0] in makers:
            return ".".join([makers[parts[0]], *parts[1:]])
        if parts[0] in imported and not imported[parts[0]].startswith("."):
            return ".".join([imported[parts[0]], *parts[1:]])
        return None

    for statement in tree.body:
        if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call):
            maker = spelled(statement.value)
            for target in statement.targets:
                if isinstance(target, ast.Name) and maker is not None:
                    makers[target.id] = maker
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in statement.decorator_list:
                maker = spelled(decorator)
                if maker is not None:
                    makers[statement.name] = maker
                    break
    return makers


def _decorator_receivers(
    decorators: list[ast.expr], makers: dict[str, str],
) -> str | None:
    """``meta["decorator_receivers"]``: for each decorator that is a method
    of a name :func:`_scan_receiver_makers` knows, the maker and the rest of
    the decorator (``typer.Typer.command`` for ``@users_app.command()``),
    space-separated in decorator order; ``None`` when there is none."""
    spelled: list[str] = []
    for decorator in decorators:
        parts = _dotted_parts(
            decorator.func if isinstance(decorator, ast.Call) else decorator,
        )
        if parts is not None and len(parts) > 1 and parts[0] in makers:
            spelled.append(".".join([makers[parts[0]], *parts[1:]]))
    return " ".join(spelled) or None


def _resolve_imported_string_constant(
    import_info: tuple[str, str],
    repo_root: Path,
) -> str | None:
    """Resolve a cross-file imported string constant.

    Given an import like ``from pkg.constants import V2_PREFIX``, finds the
    source file and extracts the value of ``V2_PREFIX = "/v2"``.

    Only resolves simple module-level string literal assignments to keep
    the implementation lightweight and predictable.

    Args:
        import_info: Tuple of (module_path, original_name) from the import.
        repo_root: Repository root for finding source files.

    Returns:
        The string value if found, or None.
    """
    module_path, original_name = import_info
    # Convert dotted module path to file path candidates
    parts = module_path.split(".")
    # Try both direct and src-layout paths
    candidates = [
        repo_root / Path(*parts).with_suffix(".py"),
        repo_root / "src" / Path(*parts).with_suffix(".py"),
    ]
    # Also try as package/__init__.py
    candidates.append(repo_root / Path(*parts) / "__init__.py")
    candidates.append(repo_root / "src" / Path(*parts) / "__init__.py")

    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            # utf-8-sig strips leading BOM; Python's own lexer does the same. INV-kitot.
            source = candidate.read_text(encoding="utf-8-sig")
            mod = ast.parse(source)
        except (SyntaxError, UnicodeDecodeError):  # pragma: no cover
            continue
        for node in ast.iter_child_nodes(mod):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == original_name
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                return node.value.value
    return None


def _resolve_string_expr(
    node: ast.expr,
    local_constants: dict[str, str],
    imports: dict[str, tuple[str, str]] | None = None,
    repo_root: Path | None = None,
) -> str | None:
    """Resolve a string expression from an AST node via constant propagation.

    Handles three patterns that commonly appear in route path arguments:

    1. Literal strings: ``"/users"`` → ``"/users"``
    2. Name references: ``BASE_URL`` → value from ``local_constants`` or imports
    3. String concatenation: ``BASE + "/users"`` → recursive resolution

    Recursion is bounded by Python's AST depth (no cycles possible in a
    single expression).  Only resolves module-level string literal
    assignments; dynamic or runtime-computed values return None.

    Args:
        node: The AST expression node to resolve.
        local_constants: Module-level ``NAME = "literal"`` assignments.
        imports: Imported names mapping ``local_name → (module, original)``.
        repo_root: Repository root for cross-file constant resolution.

    Returns:
        The resolved string value, or None if the expression cannot be
        statically resolved.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        name = node.id
        if name in local_constants:
            return local_constants[name]
        if imports and name in imports and repo_root is not None:
            return _resolve_imported_string_constant(imports[name], repo_root)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_string_expr(node.left, local_constants, imports, repo_root)
        right = _resolve_string_expr(node.right, local_constants, imports, repo_root)
        if left is not None and right is not None:
            return left + right
        return None
    return None


def _extract_flask_usage_contexts(
    tree: ast.Module,
    file_path: str,
    symbol_by_name: dict[str, Symbol],
    router_prefixes: dict[str, str] | None = None,
    local_constants: dict[str, str] | None = None,
    imports: dict[str, tuple[str, str]] | None = None,
    repo_root: Path | None = None,
    scopes_at: _ScopesAt | None = None,
    deferred: _DeferredRefs | None = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Flask/FastAPI call-based route registration.

    Creates UsageContext records that capture how view functions are used
    in add_url_rule() and add_api_route() calls. These are matched against
    YAML patterns in the enrichment phase.

    Supported patterns:
    - app.add_url_rule('/users', 'user_list', user_list)
    - app.add_url_rule('/users', view_func=user_list)
    - blueprint.add_url_rule('/items', view_func=get_items, methods=['GET'])
    - router.add_api_route('/path', handler, methods=['GET'])
    - router.add_api_route('/path', handler, response_model=Model)

    When ``router_prefixes`` is provided (from ``_scan_router_prefixes``),
    routes registered on a prefixed APIRouter have the prefix composed with
    the route path.

    When ``local_constants`` and ``imports`` are provided, resolves
    dynamic route paths built from string concatenation or module-level
    constants (e.g., ``add_url_rule(PREFIX + '/users', ...)``).

    Args:
        tree: The parsed AST module
        file_path: Path to the source file
        symbol_by_name: Lookup table for symbols defined in this file
        router_prefixes: Optional mapping of router variable names to their
            APIRouter prefix strings.
        local_constants: Module-level string constant assignments
        imports: Imported names for cross-file constant resolution
        repo_root: Repository root for cross-file constant resolution
        scopes_at: The function scopes enclosing a registration, for the
            handler reference (:func:`_resolve_local_ref`) -- an app factory
            registers the views and resources it declares in its own body.

    Returns:
        List of UsageContext records for Flask URL patterns.
    """
    contexts: list[UsageContext] = []
    _prefixes = router_prefixes or {}

    for node in walk_module(tree):
        if not isinstance(node, ast.Call):
            continue

        # Check if it's a Flask add_url_rule call (app.add_url_rule, bp.add_url_rule)
        func_name = None
        receiver_name = None
        if isinstance(node.func, ast.Attribute):
            func_name = node.func.attr
            if isinstance(node.func.value, ast.Name):
                receiver_name = node.func.value.id

        if func_name not in FLASK_URL_FUNCTIONS:
            continue

        # Flask-RESTful add_resource: first arg is class, second+ is path(s)
        # add_resource(TodoList, '/todos', '/todos/')
        if func_name == "add_resource":
            if len(node.args) < 2:
                continue
            # First arg is the resource class
            resource_arg = node.args[0]
            resource_name = None
            if isinstance(resource_arg, ast.Name):
                resource_name = resource_arg.id
            elif isinstance(resource_arg, ast.Attribute):
                resource_name = resource_arg.attr
            if resource_name is None:
                continue
            resource_ref = _local_ref_id(
                resource_arg, node, symbol_by_name, scopes_at,
            )
            # Second arg onwards are URL paths
            for path_arg in node.args[1:]:
                if isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str):
                    rpath = path_arg.value
                    normalized = rpath if rpath.startswith("/") else f"/{rpath}"
                    if receiver_name and receiver_name in _prefixes:
                        prefix = _prefixes[receiver_name].rstrip("/")
                        normalized = prefix + normalized
                    span = Span(
                        start_line=node.lineno,
                        end_line=getattr(node, "end_lineno", node.lineno),
                        start_col=getattr(node, "col_offset", 0),
                        end_col=getattr(node, "end_col_offset", 0),
                    )
                    call_name = f"{receiver_name}.{func_name}" if receiver_name else func_name
                    ctx = UsageContext.create(
                        kind="call",
                        context_name=call_name,
                        position="resource_class",
                        path=file_path,
                        span=span,
                        symbol_ref=resource_ref,
                        metadata={
                            "route_path": normalized,
                            "view_name": resource_name,
                            "args": [resource_name, rpath],
                        },
                    )
                    contexts.append(ctx)
                    _defer_route_ref(deferred, ctx, resource_arg)
            continue

        # Extract the URL pattern from the first argument
        if not node.args:  # pragma: no cover
            continue

        first_arg = node.args[0]
        route_path = _resolve_string_expr(
            first_arg,
            local_constants or {},
            imports,
            repo_root,
        )
        if route_path is None:
            if isinstance(first_arg, ast.JoinedStr):  # pragma: no cover
                continue  # Skip dynamic patterns (f-strings)
            continue  # pragma: no cover - unsupported pattern type

        # Extract view function - can be:
        # 1. Third positional arg: add_url_rule('/path', 'name', view_func)
        # 2. Second positional arg: add_api_route('/path', handler, ...)
        # 3. view_func keyword arg: add_url_rule('/path', view_func=handler)
        view_ref = None
        view_name = None
        view_expr: ast.expr | None = None

        # Check for view_func in keyword arguments
        for kw in node.keywords:
            if kw.arg == "view_func":
                if isinstance(kw.value, ast.Name):
                    view_name = kw.value.id
                elif isinstance(kw.value, ast.Attribute):
                    view_name = kw.value.attr
                if view_name is not None:
                    view_expr = kw.value
                break

        # If not found in kwargs, check positional args.
        # add_api_route: second arg is handler ('/path', handler, ...)
        # add_url_rule: third arg is handler ('/path', 'name', handler)
        handler_arg_idx = 1 if func_name == "add_api_route" else 2
        if view_name is None and len(node.args) > handler_arg_idx:
            handler_arg = node.args[handler_arg_idx]
            if isinstance(handler_arg, ast.Name):
                view_name = handler_arg.id
            elif isinstance(handler_arg, ast.Attribute):
                view_name = handler_arg.attr
            if view_name is not None:
                view_expr = handler_arg
        if view_expr is not None:
            view_ref = _local_ref_id(view_expr, node, symbol_by_name, scopes_at)

        # Extract methods if specified
        methods = None
        for kw in node.keywords:
            if kw.arg == "methods":
                if isinstance(kw.value, ast.List):
                    methods = []
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            methods.append(elt.value.upper())

        # Build metadata
        args_values = []
        for arg in node.args:
            if isinstance(arg, ast.Constant):
                args_values.append(arg.value)
            elif isinstance(arg, ast.Name):
                args_values.append(arg.id)
            elif isinstance(arg, ast.Attribute):
                parts = []
                current: ast.expr = arg
                while isinstance(current, ast.Attribute):
                    parts.append(current.attr)
                    current = current.value
                if isinstance(current, ast.Name):
                    parts.append(current.id)
                args_values.append(".".join(reversed(parts)))
            else:  # pragma: no cover
                args_values.append("<expr>")

        # Normalize route path and compose with APIRouter prefix if present
        normalized_path = route_path if route_path.startswith("/") else f"/{route_path}"
        if receiver_name and receiver_name in _prefixes:
            prefix = _prefixes[receiver_name].rstrip("/")
            normalized_path = prefix + normalized_path

        span = Span(
            start_line=node.lineno,
            end_line=getattr(node, "end_lineno", node.lineno),
            start_col=getattr(node, "col_offset", 0),
            end_col=getattr(node, "end_col_offset", 0),
        )

        # Build full call name (e.g., "app.add_url_rule")
        call_name = f"{receiver_name}.{func_name}" if receiver_name else func_name

        # Spec §9 usage_contexts[].metadata carries a single http_method
        # STRING (matching every other language's route extractor), so emit
        # one UsageContext per declared method rather than a methods list
        # (WI-kohav).
        for _method in (methods or ["GET"]):
            ctx = UsageContext.create(
                kind="call",
                context_name=call_name,
                position="view_func",
                path=file_path,
                span=span,
                symbol_ref=view_ref,
                metadata={
                    "args": args_values,
                    "route_path": normalized_path,
                    "view_name": view_name,
                    "http_method": _method,
                    "receiver": receiver_name,
                },
            )
            contexts.append(ctx)
            _defer_route_ref(deferred, ctx, view_expr)

    return contexts


def _extract_starlette_usage_contexts(
    tree: ast.Module,
    file_path: str,
    symbol_by_name: dict[str, Symbol],
    imports: dict[str, tuple[str, str]] | None = None,
    scopes_at: _ScopesAt | None = None,
    deferred: _DeferredRefs | None = None,
) -> list[UsageContext]:
    """Extract UsageContext records for Starlette ``Route`` / ``WebSocketRoute``.

    Starlette routes are constructor calls — ``Route("/path", handler, methods=[...])``
    and ``WebSocketRoute("/ws", handler)`` — typically passed as a list to a
    ``Starlette(routes=[...])`` constructor or to ``Mount(...)``. We treat both
    classes as route-registration points.

    The match is **import-scoped**: we only emit a UsageContext when the bare
    name (``Route`` / ``WebSocketRoute``) was imported from
    ``starlette.routing`` in this file. ``Route`` is a common class name and
    a global match would cause false positives.

    Args:
        tree: Parsed module AST.
        file_path: Path to the source file.
        symbol_by_name: Lookup table for symbols defined in this file.
        imports: ``{local_name: (module_path, original_name)}`` from
            ``_collect_module_constants``. When None, no contexts are emitted.

    Returns:
        UsageContext records with ``position="view_func"`` and metadata
        ``route_path`` / ``methods`` / ``view_name`` / ``args`` / ``receiver``
        (the imported class name, e.g., ``"Route"`` or ``"WebSocketRoute"``).
    """
    contexts: list[UsageContext] = []
    if not imports:
        return contexts

    # Build the set of locally-bound names that resolve to the Starlette
    # routing classes. Honors aliasing (``from starlette.routing import Route as R``).
    starlette_names: dict[str, str] = {}  # local_name → original_class_name
    for local_name, (module_path, original_name) in imports.items():
        if module_path != _STARLETTE_ROUTING_MODULE:
            continue
        if original_name not in STARLETTE_ROUTE_FUNCTIONS:
            continue
        starlette_names[local_name] = original_name

    if not starlette_names:
        return contexts

    for node in walk_module(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Name):
            continue
        local_name = node.func.id
        if local_name not in starlette_names:
            continue
        original_name = starlette_names[local_name]

        if not node.args:  # pragma: no cover - constructor with zero args is invalid
            continue

        # First arg: route path (string literal).
        first_arg = node.args[0]
        if not (isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str)):
            # Skip dynamic patterns; static analysis can't recover the path.
            continue
        route_path = first_arg.value
        normalized_path = route_path if route_path.startswith("/") else f"/{route_path}"

        # Second arg: handler function.
        view_ref = None
        view_name = None
        view_expr: ast.expr | None = None
        if len(node.args) >= 2:
            handler_arg = node.args[1]
            if isinstance(handler_arg, ast.Name):
                view_name = handler_arg.id
            elif isinstance(handler_arg, ast.Attribute):
                view_name = handler_arg.attr
            if view_name is not None:
                view_expr = handler_arg
                view_ref = _local_ref_id(
                    handler_arg, node, symbol_by_name, scopes_at,
                )

        # Methods: kwarg for Route; synthetic ["WS"] for WebSocketRoute.
        methods: list[str] | None = None
        if original_name == "WebSocketRoute":
            methods = ["WS"]
        else:
            for kw in node.keywords:
                if kw.arg == "methods" and isinstance(kw.value, ast.List):
                    extracted: list[str] = []
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            extracted.append(elt.value.upper())
                    if extracted:
                        methods = extracted

        # Build args metadata mirroring Flask's shape.
        args_values: list[str | int | float | bool | None] = []
        for arg in node.args:
            if isinstance(arg, ast.Constant):
                args_values.append(arg.value)
            elif isinstance(arg, ast.Name):
                args_values.append(arg.id)
            elif isinstance(arg, ast.Attribute):
                parts: list[str] = []
                current: ast.expr = arg
                while isinstance(current, ast.Attribute):
                    parts.append(current.attr)
                    current = current.value
                if isinstance(current, ast.Name):
                    parts.append(current.id)
                args_values.append(".".join(reversed(parts)))
            else:  # pragma: no cover - other expr forms (e.g. lambdas)
                args_values.append("<expr>")

        span = Span(
            start_line=node.lineno,
            end_line=getattr(node, "end_lineno", node.lineno),
            start_col=getattr(node, "col_offset", 0),
            end_col=getattr(node, "end_col_offset", 0),
        )
        # One UsageContext per method with an http_method STRING (spec §9;
        # matches every other language's route extractor; WI-kohav).
        for _method in (methods or ["GET"]):
            ctx = UsageContext.create(
                kind="call",
                context_name=original_name,
                position="view_func",
                path=file_path,
                span=span,
                symbol_ref=view_ref,
                metadata={
                    "args": args_values,
                    "route_path": normalized_path,
                    "view_name": view_name,
                    "http_method": _method,
                    "receiver": original_name,
                },
            )
            contexts.append(ctx)
            _defer_route_ref(deferred, ctx, view_expr)

    return contexts


#: The calls the Django and Flask route extractors own, recorded or not:
#: their rows read the ``route_path`` those extractors write.
_ROUTE_EXTRACTOR_CALLS = frozenset(DJANGO_URL_FUNCTIONS | FLASK_URL_FUNCTIONS)


#: Registrations still open after the file's own pass: the context, the
#: handler's dotted parts when this file does not declare it (else ``None``),
#: and the callee's dotted parts when an import binds its root (else
#: ``None``). ``_settle_registrations`` decides both once every file's
#: symbols are known.
_DeferredRegistrations = list[
    tuple[UsageContext, "tuple[str, ...] | None", "tuple[str, ...] | None"]
]


def _registration_callee_name(func: ast.expr) -> tuple[str | None, list[str] | None]:
    """The callee as written, and its dotted parts, for a registration.

    ``app.on_startup.append`` for ``app.on_startup.append(f)``; for a curried
    call ``app.command()(f)`` the inner callee with ``()`` appended,
    ``app.command()``. A computed callee has no name.
    """
    curried = isinstance(func, ast.Call)
    parts = _dotted_parts(func.func if isinstance(func, ast.Call) else func)
    if parts is None:
        return None, None
    return ".".join(parts) + ("()" if curried else ""), parts


def _registration_values(
    value: ast.expr, position: str,
) -> Iterator[tuple[str, ast.expr]]:
    """``(position, expression)`` for an argument, or for each element of a
    list, tuple or set literal (``[i]``) or each value of a dict literal
    (``[key]``, ``[*]`` for a key that is not a string) given as one."""
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        for index, element in enumerate(value.elts):
            yield f"{position}[{index}]", element
    elif isinstance(value, ast.Dict):
        for key, element in zip(value.keys, value.values, strict=True):
            label = (
                key.value
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
                else "*"
            )
            yield f"{position}[{label}]", element
    else:
        yield position, value


def _extract_registration_usage_contexts(
    tree: ast.AST,
    file_path: str,
    symbol_by_name: dict[str, Symbol],
    scopes_at: _ScopesAt,
    import_roots: frozenset[str],
    deferred: _DeferredRegistrations,
) -> list[UsageContext]:
    """UsageContext records for calls that hand a library a local callable.

    ``app.on_startup.append(open_pool)``, ``fire.Fire(Calculator)``,
    ``app.install(AuthPlugin())``, ``aiohttp_jinja2.setup(app,
    context_processors=[proc])``: an argument (positional or keyword, or an
    element of a list / dict literal given as one) names a function, method
    or class of the repository, or constructs a class of it, and the thing
    called is a library's. The library calls the callable later; nothing in
    the repository does. One context per such argument: kind ``call``, the
    callee as written (:func:`_registration_callee_name`), position
    ``args[i]`` / ``kwargs[name]`` (plus ``[i]`` / ``[key]`` for an element),
    ``symbol_ref`` the callable, metadata ``receiver`` / ``method`` and the
    string-literal positional arguments (``args``, for a row that reads a
    path).

    THE GATE IS THE ROWS. An argument is recorded only when a shipped
    ``usage:`` row could match the call's name AT that argument's position
    (``usage_row_names_call(name, "python", position)``; a row without a
    position takes any), so this function holds no list of framework calls,
    and a row added to a framework file is enough for its calls to be
    recorded.

    NOT RECORDED: a callee that is code of the repository (a local function
    taking a callback is an ordinary call with an ordinary edge; one imported
    from another file of the tree is dropped by ``_settle_registrations``),
    a call the route extractors above own (``DJANGO_URL_FUNCTIONS``,
    ``FLASK_URL_FUNCTIONS``: their rows read a ``route_path`` only those
    extractors write, so a context from here would make a route with no
    path), an argument that is a variable, a parameter, a lambda or a
    library object, and ``self.x`` (a bound method is not resolved here).
    A handler imported from another file is resolved there too.
    """
    from hypergumbo_core.framework_patterns import usage_row_names_call

    contexts: list[UsageContext] = []
    for node in walk_module(tree):
        if not isinstance(node, ast.Call):
            continue
        name, callee_parts = _registration_callee_name(node.func)
        if name is None or callee_parts is None:
            continue
        if callee_parts[-1] in _ROUTE_EXTRACTOR_CALLS:
            continue
        if not usage_row_names_call(name, "python"):
            continue
        callee_expr = node.func.func if isinstance(node.func, ast.Call) else node.func
        local_callee = _resolve_local_ref(callee_expr, node, symbol_by_name, scopes_at)
        if local_callee is not None and local_callee.kind in _ROUTE_HANDLER_KINDS:
            continue
        callee_deferred = (
            tuple(callee_parts) if callee_parts[0] in import_roots else None
        )
        arguments = [(f"args[{i}]", a) for i, a in enumerate(node.args)] + [
            (f"kwargs[{kw.arg}]", kw.value) for kw in node.keywords if kw.arg
        ]
        # The string-literal positional arguments up to the first other
        # one, so ``args[i]`` of the metadata is ``args[i]`` of the call.
        literal_args: list[str] = []
        for argument in node.args:
            if not (isinstance(argument, ast.Constant) and isinstance(argument.value, str)):
                break
            literal_args.append(argument.value)
        for top_position, top_value in arguments:
            for position, value in _registration_values(top_value, top_position):
                if not usage_row_names_call(name, "python", position):
                    continue
                expr = value.func if isinstance(value, ast.Call) else value
                handler = _resolve_local_ref(expr, node, symbol_by_name, scopes_at)
                handler_parts: tuple[str, ...] | None = None
                if handler is not None:
                    if handler.kind not in _ROUTE_HANDLER_KINDS:
                        continue
                    if isinstance(value, ast.Call) and handler.kind != "class":
                        continue
                else:
                    parts = _dotted_parts(expr)
                    if parts is None or parts[0] not in import_roots:
                        continue
                    handler_parts = tuple(parts)
                ctx = UsageContext.create(
                    kind="call",
                    context_name=name,
                    position=position,
                    path=file_path,
                    span=Span(
                        start_line=node.lineno,
                        end_line=getattr(node, "end_lineno", node.lineno),
                        start_col=node.col_offset,
                        end_col=getattr(node, "end_col_offset", 0),
                    ),
                    symbol_ref=handler.id if handler is not None else None,
                    metadata={
                        "receiver": ".".join(callee_parts[:-1]),
                        "method": callee_parts[-1],
                        "args": literal_args,
                        # The argument constructs the class: only a class
                        # may settle it (``_settle_registrations``).
                        "instance": isinstance(value, ast.Call),
                    },
                )
                contexts.append(ctx)
                if handler_parts is not None or callee_deferred is not None:
                    deferred.append((ctx, handler_parts, callee_deferred))
    return contexts


def _extract_py_decorator_names(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> str:
    """Extract sorted, comma-joined decorator names from an AST node.

    Walks the decorator list and extracts plain names (stripping module
    paths and arguments).  Returns a sorted, comma-joined string suitable
    for inclusion in stable_id formulas.  Returns empty string when no
    decorators are present.
    """
    names: list[str] = []
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name):
            names.append(dec.id)
        elif isinstance(dec, ast.Attribute):
            names.append(dec.attr)
        elif isinstance(dec, ast.Call):
            if isinstance(dec.func, ast.Name):
                names.append(dec.func.id)
            elif isinstance(dec.func, ast.Attribute):
                names.append(dec.func.attr)
    return ",".join(sorted(names))


def _compute_stable_id(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    containing_stable_id: str = "",
    *,
    name: str = "",
    qualified_name: str = "",
    occurrence_index: int = 0,
) -> StableId:
    """Compute a v6 stable_id for a Python function/class/method AST node.

    Delegates to the shared :func:`assemble_stable_id` (ADR-0035 §1), so the Python AST path
    and the tree-sitter ``TreeSitterAnalyzer.compute_stable_id`` path emit the identical formula::

        sha256({kind}:{param_count}:{arity_flags}:{decorators}
               :{containing_stable_id}:{name}:{qualified_name}:{occurrence_index}[:async])

    An ``async def`` takes the function branch and adds the ``:async`` marker.

    Two choices keep this producer on that shared formula (WI-gitun / INV-tazaj):

    * No class ``body_sig`` (sorted member names) is folded in. It would churn the class id on
      every member add/remove (violating §1 "survives body edits"); structural identity is
      ``shape_id``'s job, and the full scope chain in ``qualified_name`` already disambiguates.
    * ``qualified_name`` carries the FULL enclosing scope chain (enclosing classes → enclosing
      functions → local name), so same-local-name symbols in distinct scopes hash distinctly.

    ``name`` is the bare local name; callers pass the scope-qualified chain as
    ``qualified_name`` (see ``_enclosing_scope_chain``). ``occurrence_index`` is the §1
    within-scope ordinal (``0`` in the carrier).
    """
    is_function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    kind = "function" if is_function else "class"

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # isinstance (not the is_function bool) so mypy narrows node to the
        # function types that actually carry .args (ClassDef does not).
        param_count, arity_flags = _python_untyped_arity(node)
    else:
        # Classes don't carry parameters in the same way.
        param_count = 0
        arity_flags = "False,False,False"

    decorators_str = _extract_py_decorator_names(node)
    return assemble_stable_id(
        kind,
        param_count,
        arity_flags,
        decorators_str,
        containing_stable_id,
        name,
        qualified_name,
        occurrence_index,
        is_async=isinstance(node, ast.AsyncFunctionDef),
    )


def _python_untyped_arity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, str]:
    """``(parameter count, arity flags)`` of a ``def``: what its untyped-tier
    stable_id hashes (:func:`_compute_stable_id`) and, for a ``def`` whose
    signature does not normalize, its label in the scope chain
    (:func:`python_callable_label`)."""
    args = node.args
    param_count = len(args.args) + len(args.posonlyargs) + len(args.kwonlyargs)
    has_defaults = len(args.defaults) > 0 or len(args.kw_defaults) > 0
    has_varargs = args.vararg is not None
    has_kwargs = args.kwarg is not None
    return param_count, f"{has_defaults},{has_varargs},{has_kwargs}"


def _py_import_bindings(tree: ast.AST) -> list[tuple[str, str]]:
    """What each import binds, for a typed stable id (WI-palus): ``from a.b
    import C`` binds ``C`` to ``a.b.C``, ``from . import m`` binds ``m`` to
    ``.m`` (a relative import keeps its dots: the file's own module path is
    not read), ``import a.b as c`` binds ``c`` to ``a.b``, and ``import a.b``
    binds ``a`` to itself; ``from a import *`` binds nothing. Every import in
    the file is read, at any depth (``if TYPE_CHECKING:``, a function body)."""
    bindings: list[tuple[str, str]] = []
    for node in walk_module(tree):
        if isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                if alias.name == "*":
                    continue
                path = f"{module}.{alias.name}" if node.module else f"{module}{alias.name}"
                bindings.append((alias.asname or alias.name, path))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings.append((alias.asname, alias.name))
                else:
                    top = alias.name.split(".", 1)[0]
                    bindings.append((top, top))
    return bindings


def python_type_names(tree: ast.AST) -> FileTypeNames:
    """What the file's imports make a name in an annotation mean (WI-palus):
    ``Optional[List[int]]`` under ``from typing import List``
    and ``Optional[typing.List[int]]`` hash alike, as ``typing.List``.

    Bound: :func:`_py_import_bindings`. Declared: every class the file
    declares, which keeps its name (a type alias is an assignment, not read). No defaults: a builtin
    (``int``, ``list``) is not written ``builtins.int``, so there is no second
    spelling to fold. A string annotation (``"Foo"``) is a string and is left
    as written. The head of each annotation keeps the name it is cut to
    (``normalize_type``)."""
    declared = {node.name for node in walk_module(tree) if isinstance(node, ast.ClassDef)}
    return file_type_names(_py_import_bindings(tree), declared=declared)


def python_callable_stable_id(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    kind: str,
    containing_stable_id: str,
    modifiers: list[str],
    *,
    name: str,
    qualified_name: str,
) -> StableId:
    """The Python producer's stable_id for a ``def`` (function or method).

    Typed tier first (spec §6 typed tier): ``make_typed_stable_id`` over the
    normalized signature (parameter names, then annotations, ``self`` dropped),
    the visibility the name convention gives, and the decorator names. The
    untyped tier (:func:`_compute_stable_id`: parameter count and flags) is the
    fallback for a signature that does not normalize. ``containing_stable_id``
    is the file anchor for a function and the owning class's id for a method;
    ``qualified_name`` carries the scope chain.

    One definition for every ``def`` the Python AST path sees: ``py.py``'s
    functions and methods, and the code cells of a notebook (``jupyter.py``),
    so a notebook's functions take the same formula as a module's.
    """
    norm_sig, decorators = _python_callable_hashed(node)
    if norm_sig:
        return make_typed_stable_id(
            kind, norm_sig, visibility_from_modifiers(modifiers),
            containing_stable_id, decorators,
            name=name, qualified_name=qualified_name,
            is_async=isinstance(node, ast.AsyncFunctionDef),
        )
    # Defensive: the hashed text is never cut, so it always has its closing
    # paren and normalizes (WI-gikif).
    return _compute_stable_id(  # pragma: no cover
        node, containing_stable_id=containing_stable_id,
        name=name, qualified_name=qualified_name,
    )


def python_method_stable_id(
    item: ast.FunctionDef | ast.AsyncFunctionDef,
    cls: ast.ClassDef,
    class_stable_id: str,
    parent_of: Mapping[int, ast.AST],
) -> StableId:
    """The stable_id of ``item``, a ``def`` of ``cls``'s body
    (:func:`_class_body_defs`): kind ``method``, the class's id as the
    owner, and the class's name, the branch arms between the class and the
    ``def`` (decision C1, WI-vijov: ``C.if.g``; a direct method has none) and
    the method's name hashed as its qualified name. The one method formula
    for ``py.py`` and ``jupyter.py`` (a notebook method is a method of its
    class; history: WI-sinoz-mafid)."""
    arms = python_scope_labels(item, parent_of, arms=True)[
        len(python_scope_labels(cls, parent_of, arms=True)) + 1:
    ]
    return python_callable_stable_id(
        item, "method", class_stable_id,
        _python_visibility_modifiers(f"{cls.name}.{item.name}"),
        name=item.name, qualified_name=".".join([cls.name, *arms, item.name]),
    )


def _python_callable_hashed(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[str | None, str]:
    """What a ``def``'s typed stable_id hashes beside its name and scope: its
    normalized signature (``None`` when the signature does not normalize) and
    its decorator names. The one reader for the ``def``'s own id
    (:func:`python_callable_stable_id`) and for its label in the scope chain of
    what it declares (:func:`python_callable_label`), so the two cannot
    disagree."""
    names, clause = _python_type_parameters(node)
    norm = normalize_python_signature(_format_function_signature(node), names or None)
    if norm is not None and clause:
        norm = clause + norm
    return norm, _extract_py_decorator_names(node)


def _python_type_parameters(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[list[str], str]:
    """A ``def``'s own PEP 695 type parameters and their clause, renamed by
    position: ``def f[T: int, *Ts, **P]`` -> ``(["T", "Ts", "P"],
    "[$0: int, *$1, **$2]")``; ``([], "")`` without a clause (and on a
    Python whose ``ast`` has no ``type_params``).

    The steps of ``analyze.base.declared_type_parameters``, the tree-sitter
    languages' reader (Kotlin ``fun <T : Number>``): the clause text, every
    other name written through the file's imports (``canonical_type_names``)
    and each type parameter as its position (``normalize_generic_params``),
    so a bound or the number of type parameters is hashed and renaming ``T``
    moves no id (WI-gikif). ``ast.unparse`` writes each parameter as Python
    spells it, whatever the layout.
    """
    from hypergumbo_core.analyze.base import canonical_type_names, normalize_generic_params

    params = getattr(node, "type_params", None) or []
    if not params:
        return [], ""
    names = [p.name for p in params]
    clause = canonical_type_names(
        "[" + ", ".join(ast.unparse(p) for p in params) + "]", skip=names,
    )
    return names, normalize_generic_params(clause, names)


def python_callable_label(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """A ``def``'s label in the scope chain (:func:`python_scope_labels`): its
    name and what its own id hashes beside it (:func:`_python_callable_hashed`),
    canonically spaced (``layout_free``), its decorator names and ``async``
    first: ``f(int)``, ``f(x,y)``, ``property p``, ``setter p(v)``,
    ``staticmethod f``, ``async f``. A ``def`` whose signature does not
    normalize is labelled by what its untyped id hashes instead
    (:func:`_python_untyped_arity`): ``f 3:False,False,False``.

    A name alone is shared by a ``@property`` getter and its ``@p.setter``, by
    a ``@staticmethod`` and a method of one name, and by two redefinitions of
    ``def f``, so a name-only label would tie the declarations local to them
    (history: WI-finam; Swift's counterpart: WI-podor). A ``def`` whose
    hashed text is ``()`` with no decorator and no ``async`` keeps its bare
    name, so what it declares hashes as under a name-only chain; a name
    followed by ``(`` or a space is never a bare name, so the spellings
    cannot meet. Two redefinitions with the same signature and
    decorators get one label: nothing they declare tells them apart.
    """
    norm_sig, decorators = _python_callable_hashed(node)
    if norm_sig is None:  # pragma: no cover - defensive, as in python_callable_stable_id
        count, flags = _python_untyped_arity(node)
        label = f"{node.name} {count}:{flags}"
    else:
        text = layout_free(norm_sig, separators=True)
        label = node.name if text in ("", "()") else node.name + text
    words = [decorators] if decorators else []
    if isinstance(node, ast.AsyncFunctionDef):
        words.append("async")
    return " ".join((*words, label))


#: The statements a branch arm label is read from: ``try`` and, on Python
#: 3.11+, ``try`` with ``except*`` (:func:`_branch_arm_label`).
_TRY_STATEMENTS: tuple[type[ast.stmt], ...] = tuple(
    t for t in (ast.Try, getattr(ast, "TryStar", None)) if t is not None
)


def _branch_arm_label(statement: ast.AST, child: ast.AST) -> str | None:
    """The keyword of the branch arm of ``statement`` that holds ``child``,
    or ``None`` when ``statement`` is no branch (decision C1, WI-vijov):
    ``if`` / ``else`` of an ``if`` (an ``elif`` is an ``if`` in an ``else``),
    ``try`` / ``else`` / ``finally`` of a ``try``, and ``except`` for an
    exception handler (the handler holds its body; the ``try`` holds the
    handler and labels nothing for it). The keyword only: never the
    condition or the exception type, never an ordinal. A keyword cannot be
    a class or ``def`` name, so the label meets no declared name."""
    if isinstance(statement, ast.ExceptHandler):
        return "except"
    arms: tuple[tuple[str, list[ast.stmt]], ...] = ()
    if isinstance(statement, ast.If):
        arms = (("if", statement.body), ("else", statement.orelse))
    elif isinstance(statement, _TRY_STATEMENTS):
        try_statement = cast(ast.Try, statement)  # ast.TryStar has the same fields
        arms = (
            ("try", try_statement.body), ("else", try_statement.orelse),
            ("finally", try_statement.finalbody),
        )
    for keyword, stmts in arms:
        if any(stmt is child for stmt in stmts):
            return keyword
    return None


def python_scope_labels(
    node: ast.AST, parent_of: Mapping[int, ast.AST], *, arms: bool = False,
) -> list[str]:
    """The labels of the classes and functions enclosing ``node``, outermost
    first: the chain a Python stable_id hashes beside the symbol's own name
    (ADR-0035 §1, WI-gitun). ``parent_of`` maps ``id(child)`` to its parent.

    A class is labelled by its name, a ``def`` by :func:`python_callable_label`
    (its name, hashed signature, decorators, ``async``): labelled by its bare
    name, two same-named locals of a getter and its setter, or of two
    redefinitions of ``def f``, would tie (history: WI-finam). These labels
    are the identity chain only: the in-module name a Symbol's
    ``qualified_name`` field and the name registries carry does not use
    them. Used by ``py.py`` and ``jupyter.py``.

    ``arms`` (the stable ids of ``py.py`` and ``jupyter.py``): each branch
    arm between two scopes is a label too, by its keyword
    (:func:`_branch_arm_label`), so the two ``def f`` of a ``try`` /
    ``except`` or of an ``if`` / ``else`` do not tie (decision C1,
    WI-vijov). Two arms of one keyword
    in one scope (two ``if`` statements) still tie. Without ``arms`` the
    chain is the one the name registry is keyed by.
    """
    chain: list[str] = []
    child = node
    current = parent_of.get(id(node))
    while current is not None:
        if isinstance(current, ast.ClassDef):
            chain.append(current.name)
        elif isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            chain.append(python_callable_label(current))
        elif arms:
            keyword = _branch_arm_label(current, child)
            if keyword is not None:
                chain.append(keyword)
        child = current
        current = parent_of.get(id(current))
    chain.reverse()
    return chain


def _ast_structure(node: ast.AST) -> str:
    """Generate structural representation of an AST node, ignoring names/literals."""
    parts = [type(node).__name__]

    for child in ast.iter_child_nodes(node):
        # Skip name nodes and constants (we want structure only)
        if isinstance(child, (ast.Name, ast.Constant, ast.arg)):
            parts.append(type(child).__name__)
        else:
            parts.append(_ast_structure(child))

    return f"({','.join(parts)})"


def _compute_shape_id(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    kind: str,
) -> ShapeId:
    """Compute shape_id based on AST structure (ignores variable names/literals).

    ``sha256(kind:NodeType(ast_structure))`` where the body structure is a
    normalized representation of the control flow and nesting.

    The symbol ``kind`` (``class`` / ``method`` / ``function``) and the concrete
    AST node type are folded into the hashed prefix so that structurally-trivial
    symbols of *different* kinds do not collide (WI-linon): a module-level
    function and a class method are both ``ast.FunctionDef`` with ``self``
    absent from the body, and a docstring-only ``async def`` has the same body
    skeleton as a docstring-only ``class``, so the body alone cannot tell them
    apart. Using ``type(node).__name__`` in the prefix also discriminates
    sync from async defs of the same kind. Same-kind, same-structure symbols
    still share a shape_id — the one non-redundant capability shape_id adds over
    ``fingerprint`` (clustering structural clones, spec §337/§342).
    """
    body_parts = [_ast_structure(stmt) for stmt in node.body]
    return mint_shape_id(f"{kind}:{type(node).__name__}({','.join(body_parts)})")


def _compute_value_shape_id(node: ast.AST, kind: str) -> ShapeId:
    """Compute shape_id for a body-less value symbol — variable or field (WI-luzut).

    ``_compute_shape_id`` hashes a node's ``.body`` (control-flow skeleton), but
    a module-level assignment or a class attribute has no body, so this gives
    it one instead of ``shape_id=None``. Its structural shape is the whole
    assignment statement's AST skeleton with identifiers and literals stripped
    (exactly what :func:`_ast_structure` produces), so ``X = 5``
    (``…Constant``), ``X = foo(a)`` (``…Call``), and ``X: int = compute()``
    (``AnnAssign``) get distinct shape_ids. The symbol ``kind``
    (``variable`` / ``field``) is folded into the hashed prefix on the same
    WI-linon discipline as callables, so a module variable and a class field
    with an identical assignment shape do not collide. Two same-shape
    assignments still share a shape_id — the structural-clone signal
    ``shape_id`` exists to provide (WI-vogij; spec §337/§342).
    """
    return mint_shape_id(f"{kind}:{_ast_structure(node)}")


PASS_ID = make_pass_id("python")


def _compute_cyclomatic_complexity(node: ast.AST) -> int:
    """Compute McCabe cyclomatic complexity for a function or class.

    Cyclomatic complexity = number of decision points + 1.

    Decision points counted:
    - if (each elif counts separately)
    - for loops
    - while loops
    - except handlers
    - boolean operators (and, or)
    - conditional expressions (ternary)
    - match/case statements (Python 3.10+)
    - comprehensions with if clauses

    NOT counted: `with` / `async with` (WI-gapir). A context manager is not a
    branch — it introduces no alternative path through the function, so counting
    it inflates the score above the McCabe definition this docstring, the spec
    and the schema all name, and above what the reference implementations
    (flake8's `mccabe`, radon) report.

    Returns 1 for straight-line code (no branches).
    """
    complexity = 1  # Base complexity

    for child in ast.walk(node):
        # Conditional statements
        if isinstance(child, ast.If):
            complexity += 1
        # Loops
        elif isinstance(child, (ast.For, ast.While, ast.AsyncFor)):
            complexity += 1
        # Exception handlers (each except clause adds a branch)
        elif isinstance(child, ast.ExceptHandler):
            complexity += 1
        # Boolean operators in conditions
        elif isinstance(child, ast.BoolOp):
            # and/or each add (n-1) where n is number of operands
            complexity += len(child.values) - 1
        # Conditional expressions (ternary: x if cond else y)
        elif isinstance(child, ast.IfExp):
            complexity += 1
        # Comprehensions with if clauses
        elif isinstance(child, ast.comprehension):
            complexity += len(child.ifs)
        # Match/case (Python 3.10+)
        elif isinstance(child, ast.Match):
            # Each case is a branch
            complexity += len(child.cases)

    return complexity


def _compute_line_span(node: ast.AST) -> int:
    """Compute lines of code for a function or class.

    Returns end_line - start_line + 1.
    """
    # Callers pass function/class def nodes; ast.stmt carries lineno/end_lineno
    # (the ast.AST base does not). Narrow without tightening the signature,
    # which would cascade to the ast.AST-typed call sites.
    assert isinstance(node, ast.stmt)
    start = node.lineno
    end = getattr(node, "end_lineno", node.lineno)
    return end - start + 1


@dataclass
class FileAnalysis:
    """Intermediate analysis result for a single file.

    Note on type inference: Variable method calls (e.g., stub.method()) are resolved
    from constructor calls (stub = Client()) and from annotated return types
    (stub = get_client() where get_client() -> Client).
    """

    symbols: list[Symbol]
    # The file's name registry. Every declaration is keyed by its FULL scope
    # chain: ``f`` / ``A`` / ``X`` for a module-level function, class or
    # variable, ``A.B`` and ``A.B.go`` for a nested class and its method,
    # ``A.B.x`` for its attribute, ``outer.Local`` / ``outer.inner`` for a
    # class or function declared in a function. So a key without a dot is a
    # module-level binding, the only thing a bare name can mean outside a
    # function, and a dotted name is resolved by walking it from its root
    # (``_class_member``). ``"<module>"`` is the file symbol.
    symbol_by_name: dict[str, Symbol]
    # Maps imported name -> (module_name, original_name)
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Maps local alias -> module_name for 'import X' and 'import X as Y'
    module_imports: dict[str, str] = field(default_factory=dict)
    # The parsed AST tree (kept to avoid re-parsing)
    tree: ast.AST | None = None
    # Usage contexts for call-based patterns (Django URL patterns, etc.)
    usage_contexts: list[UsageContext] = field(default_factory=list)
    # Original source text (for library_patterns regex scanning during
    # dataflow annotation — see annotate_dataflow_ast).
    source: str = ""
    # INV-mofav: per-enclosing-function inner scope. Maps the enclosing
    # function Symbol's id to {short_name -> nested Symbol}. Lets call
    # resolution see bare-name calls to inner helpers without polluting
    # the flat symbol_by_name dict.
    nested_by_parent_id: dict[str, dict[str, "Symbol"]] = field(default_factory=dict)
    # INV-mofav: maps AST FunctionDef/AsyncFunctionDef node id -> Symbol.
    # Used by edge extraction to resolve the caller Symbol for nested
    # functions (which aren't registered in the flat symbol_by_name dict).
    # AST node ids are stable within a single process; this field is only
    # consumed in the same process that produced the tree.
    func_symbol_by_node_id: dict[int, "Symbol"] = field(default_factory=dict)
    # WI-muzav-nugak: maps AST ClassDef node id -> Symbol, so edge extraction
    # anchors a class-body call on the class that lexically holds it. A name
    # lookup cannot: every Django model's ``Meta`` shares one name.
    class_symbol_by_node_id: dict[int, "Symbol"] = field(default_factory=dict)
    # Maps every function/method Symbol.id to its NEAREST
    # enclosing FUNCTION Symbol.id (ClassDef ancestors are passed through).
    # Materializes the lexical scope chain for _build_scope_stack; unlike
    # nested_by_parent_id it records methods AS CHILDREN (a method's enclosing
    # function is a real scope) though never as a nested-scope VALUE.
    enclosing_func_id: dict[str, str] = field(default_factory=dict)
    # Maps a function/method Symbol.id to the set of names it
    # binds locally (params/assignments/imports/global, minus nonlocal) — the
    # LEGB "L" shadow set consulted by ScopeStack.lookup_enclosing.
    local_names_by_func_id: dict[str, frozenset[str]] = field(default_factory=dict)
    # A function/method Symbol.id -> the imports written in that function's own
    # body, ``(symbol_imports, module_imports)``: locals of the function and of
    # the functions nested in it (:func:`_extract_scoped_imports`). ``imports``
    # and ``module_imports`` above are the file's tables.
    own_imports_by_func_id: dict[
        str, tuple[dict[str, tuple[str, str]], dict[str, str]]
    ] = field(default_factory=dict)
    # WI-supat: AUTHORITATIVE method Symbol.id -> enclosing class Symbol.id.
    # Built where both symbols are lexically in hand, so it is immune to the
    # bare-name last-write-wins clobber a symbol_by_name lookup would suffer on
    # same-short-name / nested classes. Lets the Site-1 / Site-3 producers stamp a
    # concrete, CORRECT enclosing_class_id (which the inherited_calls linker uses
    # to resolve a namesake collision precisely instead of biasing to unresolved).
    method_to_enclosing_class_id: dict[str, str] = field(default_factory=dict)
    # WI-kutal: class Symbol.id -> {short name -> Symbol} for the ``def`` and
    # ``class`` statements of the class's OWN body (no inherited members). The
    # table ``self.x()`` resolves against once the class ``self`` denotes is
    # known by position.
    methods_by_class_id: dict[str, dict[str, "Symbol"]] = field(default_factory=dict)
    # Function/method Symbol.id -> {class name -> Symbol} for the classes
    # declared directly in that function's body. With ``nested_by_parent_id``
    # (nested functions) these are the defs a function's frame binds, so a
    # bare name inside the function reaches its local class and a bare name
    # anywhere else does not.
    local_classes_by_func_id: dict[str, dict[str, "Symbol"]] = field(default_factory=dict)
    # Route registrations whose handler this file does not declare: the
    # UsageContext, the handler expression's dotted parts, and the route
    # marker minted for it (``None`` for the marker-less Flask / FastAPI
    # forms). ``_resolve_imported_route_handlers`` walks each through this
    # file's imports once every file's symbols are registered.
    deferred_route_refs: list[
        tuple[UsageContext, tuple[str, ...], "Symbol | None"]
    ] = field(default_factory=list)
    # Registrations (``_extract_registration_usage_contexts``) whose handler
    # or callee goes through an import; ``_settle_registrations`` resolves
    # the handler and drops a context whose callee is the repository's.
    deferred_registrations: _DeferredRegistrations = field(default_factory=list)


_PYTHON_PROJECT_MANIFESTS = frozenset({"pyproject.toml", "setup.py", "setup.cfg"})

# The top-level directory names setuptools' flat-layout auto-discovery never
# installs as packages (``setuptools.discovery.FlatLayoutPackageFinder
# .DEFAULT_EXCLUDE``, setuptools 84.2.0, without its ``.*`` sub-package twins;
# its ``[._]*`` pattern is the leading-``.``/``_`` test in
# ``_is_flat_layout_package``).
_FLAT_LAYOUT_EXCLUDE = frozenset({
    "ci", "bin", "debian", "doc", "docs", "documentation", "manpages", "news",
    "newsfragments", "changelog", "test", "tests", "unit_test", "unit_tests",
    "example", "examples", "scripts", "tools", "util", "utils", "python",
    "build", "dist", "venv", "env", "requirements", "tasks", "fabfile",
    "site_scons", "benchmark", "benchmarks", "exercise", "exercises", "htmlcov",
})


def _is_flat_layout_package(directory: Path) -> bool:
    """Would a flat-layout project install ``directory`` as a top-level package?"""
    name = directory.name
    return (
        name.isidentifier()
        and not name.startswith(("_", "."))
        and name not in _FLAT_LAYOUT_EXCLUDE
        and (directory / "__init__.py").exists()
    )


def _is_src_root(entry: Path) -> bool:
    """A directory named ``src`` that is not a package but holds one."""
    if entry.name != "src" or (entry / "__init__.py").exists():
        return False
    try:
        return any(
            (c / "__init__.py").exists() for c in entry.iterdir() if c.is_dir()
        )
    except (PermissionError, OSError):  # pragma: no cover
        return False


def _detect_source_roots(repo_root: Path) -> list[Path]:
    """Detect every source root inside ``repo_root``: src/ layouts and flat members.

    A *src root* is a directory named ``src`` that:
    1. is not itself a Python package (no ``__init__.py`` in it), and
    2. contains at least one Python package (a child dir with ``__init__.py``).

    Supports both the traditional single-root layout (``repo/src/<pkg>/``)
    and monorepo layouts where each package owns its own src dir
    (``repo/packages/<pkg>/src/<mod>/``, ``repo/libs/<lib>/src/<mod>/``, …).
    Without this multi-root detection a file under
    ``packages/hypergumbo-core/src/hypergumbo_core/taxonomy.py`` would be
    derived as the path-shaped module qualifier
    ``packages.hypergumbo-core.src.hypergumbo_core.taxonomy`` — invalid
    Python (hyphen) and not the real importable name (WI-davan E1).

    A *flat member root* (WI-homih) is a directory below ``repo_root`` that
    holds a Python project manifest (``pyproject.toml`` / ``setup.py`` /
    ``setup.cfg``), has no src root of its own, and has at least one child
    that a flat-layout install would put on ``sys.path`` as a package
    (``_is_flat_layout_package``: setuptools' own discovery rule). Installed,
    ``packages/pkg-c/pkg_c/tools.py`` is ``pkg_c.tools``; named from the repo
    root it would be ``packages.pkg-c.pkg_c.tools`` and nothing in the tree
    would be ``pkg_c``, so every import of it would mint an external stand-in
    (INV-nuzas).
    The repo root itself is never listed: its files are already named from it.
    A flat root covers only its packages (``_module_name_from_path``), so its
    ``tests/`` keep their repo-path names, and a package name two flat members
    both supply roots NEITHER (poetry's test fixtures hold many projects with a
    ``simple_project/`` each): a module name must name one file.

    Implementation: iterative directory walk. Skips
    ``discovery.manifest_walk_skip()`` names, content-claimed dependency dirs
    and dot-prefixed dirs to avoid `.git` / `node_modules` / virtualenvs /
    build outputs. When a ``src`` directory satisfies both conditions, it
    is collected and not descended into; nested ``src`` directories
    deeper inside another source root are not searched (they would be
    inside the package, not separate roots). A flat member is descended into.

    Returns a list sorted by path (deterministic for tests and consumers).
    """
    from hypergumbo_core.discovery import manifest_walk_skip, walks_into

    skip = manifest_walk_skip()
    roots: list[Path] = []
    flat: dict[Path, list[str]] = {}
    stack: list[Path] = [repo_root]
    while stack:
        cur = stack.pop()
        try:
            entries = list(cur.iterdir())
        except (PermissionError, OSError):  # pragma: no cover
            continue
        has_src_root = False
        packages: list[str] = []
        for entry in entries:
            # INV-pivir: never into a directory symlink (a cycle is unbounded).
            if not walks_into(entry, skip):
                continue
            if entry.name == "src":
                # Classify and stop descending — either a source root, a
                # package itself, or a dir whose children aren't packages.
                if _is_src_root(entry):
                    roots.append(entry)
                    has_src_root = True
                continue
            if _is_flat_layout_package(entry):
                packages.append(entry.name)
            stack.append(entry)
        if (
            cur != repo_root and packages and not has_src_root
            and any(e.name in _PYTHON_PROJECT_MANIFESTS for e in entries)
        ):
            flat[cur] = packages
    supplied = Counter(name for names in flat.values() for name in names)
    roots.extend(
        member for member, names in flat.items()
        if all(supplied[name] == 1 for name in names)
    )
    return sorted(roots)


def _root_covers(root: Path, py_file: Path) -> bool:
    """Does source root ``root`` name ``py_file``? (``py_file`` is below it.)

    A src root covers everything below it. A flat member root covers only the
    files inside one of its installable packages (``_detect_source_roots``).
    """
    if root.name == "src":
        return True
    parts = py_file.relative_to(root).parts
    return len(parts) > 1 and _is_flat_layout_package(root / parts[0])


def _module_name_from_path(
    py_file: Path,
    repo_root: Path,
    source_roots: list[Path] | None = None,
) -> str:
    """Convert a file path to a Python module name.

    E.g., ``/repo/utils.py`` -> ``utils``, ``/repo/pkg/mod.py`` -> ``pkg.mod``.

    If ``source_roots`` is provided, paths under any source root that covers
    the file (``_root_covers``) are computed relative to the *most-specific*
    (longest-path) one.
    """
    roots = source_roots or []
    # Pick the most-specific (deepest) source root that covers the file
    matching = [r for r in roots if py_file.is_relative_to(r) and _root_covers(r, py_file)]
    if matching:
        best = max(matching, key=lambda r: len(r.parts))
        try:
            rel_path = py_file.relative_to(best)
        except ValueError:  # pragma: no cover
            rel_path = py_file.relative_to(repo_root)
    else:
        try:
            rel_path = py_file.relative_to(repo_root)
        except ValueError:
            rel_path = py_file
    # Remove .py extension and convert path separators to dots
    return str(rel_path.with_suffix("")).replace("/", ".").replace("\\", ".")


def _resolve_relative_import(
    module: str | None, level: int, importing_module: str
) -> str:
    """Resolve a relative import to an absolute module name.

    Args:
        module: The module part of the import (e.g., 'utils' in 'from ..utils import X')
        level: The number of dots (0 for absolute, 1 for '.', 2 for '..', etc.)
        importing_module: The fully qualified name of the importing module

    Returns:
        The resolved absolute module name.

    Example:
        _resolve_relative_import('utils', 2, 'pkg.sub.main') -> 'pkg.utils'
    """
    if level == 0:
        # Absolute import
        return module or ""

    # Split the importing module into parts
    parts = importing_module.split(".")

    # Go up 'level' levels (level=1 means same package, level=2 means parent, etc.)
    # We go up (level) levels from the module's package (excluding the module name itself)
    # So for 'pkg.sub.main' with level=2, we go up 2 from 'pkg.sub' -> 'pkg'
    if level > len(parts):
        # Can't go up that many levels, return as-is
        return module or ""

    base_parts = parts[:-level] if level <= len(parts) else []
    if module:
        base_parts.append(module)

    return ".".join(base_parts)


def _extract_imports(
    tree: ast.AST, importing_module: str
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Extract import mappings from AST with relative import resolution.

    Args:
        tree: The parsed AST
        importing_module: The fully qualified name of the importing module

    Returns a tuple of:
        - symbol_imports: dict mapping local name -> (resolved_module_name, original_name)
          For 'from utils import helper', returns {'helper': ('utils', 'helper')}.
          For 'from ..utils import helper' in 'pkg.sub.main', returns {'helper': ('pkg.utils', 'helper')}.
        - module_imports: dict mapping local alias -> module_name
          For 'import demo_pb2_grpc', returns {'demo_pb2_grpc': 'demo_pb2_grpc'}.
          For 'import numpy as np', returns {'np': 'numpy'}.

    These are the FILE's tables (:func:`_extract_scoped_imports`): an import
    inside a function is in them only when its name means the same thing
    everywhere in the file.
    """
    symbol_imports, module_imports, _ = _extract_scoped_imports(tree, importing_module)
    return symbol_imports, module_imports


def _add_import_bindings(
    node: "ast.Import | ast.ImportFrom", importing_module: str,
    symbol_imports: dict[str, tuple[str, str]], module_imports: dict[str, str],
) -> None:
    """Add the names one ``import`` / ``from ... import`` statement binds."""
    if isinstance(node, ast.ImportFrom):
        resolved_module = _resolve_relative_import(
            node.module, node.level, importing_module
        )
        if resolved_module:  # Skip if we couldn't resolve
            for alias in node.names:
                local_name = alias.asname if alias.asname else alias.name
                symbol_imports[local_name] = (resolved_module, alias.name)
        return
    # Handle 'import X' and 'import X as Y'
    for alias in node.names:
        module_name = alias.name
        local_name = alias.asname if alias.asname else alias.name
        module_imports[local_name] = module_name
        # WI-zigah: for `import pkg.subpkg` with no alias, Python binds
        # only the top-level `pkg` name. Call sites see
        # `pkg.subpkg.func(...)` where `pkg` is the AST root — so the
        # full dotted `local_name` is dead data no downstream lookup
        # reaches. Record the top-level binding so the chain walker
        # in _process_call can canonicalize the qualified path.
        if alias.asname is None and "." in module_name:
            top_level = module_name.split(".", 1)[0]
            module_imports.setdefault(top_level, top_level)


#: One scope's import bindings: ``(symbol_imports, module_imports)``.
_ImportTables = tuple[dict[str, tuple[str, str]], dict[str, str]]


def _extract_scoped_imports(
    tree: ast.AST, importing_module: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, str], dict[int, _ImportTables]]:
    """The file's import tables, and each function's own imports.

    An import statement inside a ``def`` binds a local of that function, seen
    by the functions nested in it and by nothing else. One table per file,
    filled in walk order, made two functions that bind one name to different
    modules share whichever came last: a ``json.dumps`` call was named
    ``pickle.dumps``.

    Returns ``(symbol_imports, module_imports, own)``:

    - the FILE tables: every import outside a function (a class body's
      included, as before), plus each function-local binding whose name has
      exactly one meaning in the file. A name bound to two different things
      is left to the module-level binding, or out: an unresolved name beats a
      guess. Readers that see no function (cross-file lookups, class-field
      typing) keep reading these;
    - ``own``: ``id(FunctionDef node) -> (symbol_imports, module_imports)``
      for each function with imports of its own (not its nested functions');
      the edge pass layers them over the file tables for the function and the
      functions nested in it.
    """
    parent: dict[int, ast.AST] = {}
    for node in walk_module(tree):
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node

    def _owner(node: ast.AST) -> "ast.AST | None":
        cur = parent.get(id(node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return cur
            if isinstance(cur, ast.ClassDef):
                return None  # a class body binds class attributes, as before
            cur = parent.get(id(cur))
        return None

    symbol_imports: dict[str, tuple[str, str]] = {}
    module_imports: dict[str, str] = {}
    own: dict[int, _ImportTables] = {}
    for node in walk_module(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        owner = _owner(node)
        if owner is None:
            _add_import_bindings(node, importing_module, symbol_imports, module_imports)
        else:
            tables = own.setdefault(id(owner), ({}, {}))
            _add_import_bindings(node, importing_module, tables[0], tables[1])

    # A function-local name whose every binding in the file agrees is the
    # same import wherever it is read: keep it in the file tables, as before.
    # The two tables are one namespace (``from x import y as n`` in one
    # function, ``import z as n`` in another is a disagreement).
    seen_symbols: dict[str, set[tuple[str, str]]] = {}
    seen_modules: dict[str, set[str]] = {}
    for own_symbols, own_modules in own.values():
        for name, symbol_value in own_symbols.items():
            seen_symbols.setdefault(name, set()).add(symbol_value)
        for name, module_value in own_modules.items():
            seen_modules.setdefault(name, set()).add(module_value)
    for name in (*seen_symbols, *seen_modules):
        if name in symbol_imports or name in module_imports:
            continue
        symbol_values = seen_symbols.get(name, set())
        module_values = seen_modules.get(name, set())
        if len(symbol_values) + len(module_values) != 1:
            continue
        if symbol_values:
            symbol_imports[name] = next(iter(symbol_values))
        else:
            module_imports[name] = next(iter(module_values))
    return symbol_imports, module_imports, own


def _function_import_tables(
    file_tables: _ImportTables, chain: "list[_ImportTables]",
) -> _ImportTables:
    """The import tables a function reads: the file's, then each enclosing
    function's own imports outermost first, then its own. A name a scope
    binds replaces the name in BOTH tables, since one name has one meaning."""
    symbol_imports, module_imports = dict(file_tables[0]), dict(file_tables[1])
    for own_symbols, own_modules in chain:
        for name in (*own_symbols, *own_modules):
            symbol_imports.pop(name, None)
            module_imports.pop(name, None)
        symbol_imports.update(own_symbols)
        module_imports.update(own_modules)
    return symbol_imports, module_imports


def _importer_sys_path_dir(
    importing_module: str, tree: ast.AST, module_to_file_id: dict[str, str],
) -> str | None:
    """The dotted in-tree directory the importer's own run puts on
    ``sys.path``, or None (INV-tugim).

    Two runs put a directory BELOW the source root there, and only these:

    * pytest's default ``prepend`` import mode inserts a test-tree file's
      basedir: the nearest directory upward that is not a package (has no
      ``__init__.py``; pytest's own rule). A test-tree file is one pytest
      collects (``test_*.py``, ``*_test.py``, ``conftest.py``) or a support
      module under a ``tests``/``test`` directory, imported while that basedir
      is on the path.
    * a script run directly (a top-level main guard, not ``__main__.py``,
      which runs as ``-m``) in a directory that is not a package: Python puts
      the script's own directory first.

    Anything else is imported by its dotted name and its directory is never
    on ``sys.path``; a library module in a PEP 420 namespace package
    (``src/poetry/`` has no ``__init__.py``) does not see ``src/poetry/json``
    as ``json``. A package is a directory whose dotted name is a key of
    ``module_to_file_id`` (its ``__init__.py`` put it there). The source root
    itself yields None: a key there is already tried as-is.
    """
    parts = importing_module.split(".")
    name, dirs = parts[-1], parts[:-1]
    in_test_tree = (
        name.startswith("test_") or name.endswith("_test") or name == "conftest"
        or any(d in ("tests", "test") for d in dirs)
    )
    if in_test_tree:
        while dirs and ".".join(dirs) in module_to_file_id:
            dirs.pop()
    elif not (
        name != "__main__"
        and isinstance(tree, ast.Module) and _has_main_guard(tree)
        and ".".join(dirs) not in module_to_file_id
    ):
        return None
    return ".".join(dirs) or None


#: How many files a name is followed through when a module passes on a name
#: it imports (``from .impl import Thing`` in a package ``__init__.py``): a
#: chain longer than this is not code a person wrote.
_REEXPORT_DEPTH = 8


def _in_test_tree(py_file: Path, repo_root: Path) -> bool:
    """Is ``py_file`` a file pytest collects or a module of a test directory
    (the test tree of ``_importer_sys_path_dir``)?"""
    name = py_file.stem
    try:
        dirs = py_file.relative_to(repo_root).parts[:-1]
    except ValueError:  # pragma: no cover - every analysed file is under the root
        dirs = ()
    return (
        name.startswith("test_") or name.endswith("_test") or name == "conftest"
        or any(d in ("tests", "test") for d in dirs)
    )


#: The calls whose value the path evaluator computes, by the canonical name the
#: file's imports give them (``from pathlib import Path`` makes ``Path``
#: ``pathlib.Path``; ``import os`` makes ``os.path.join`` itself).
_PATH_CONSTRUCTORS = frozenset({"pathlib.Path", "pathlib.PurePath", "pathlib.PosixPath"})
_PATH_STRING_CALLS = frozenset({"str", "os.fspath"})
_OS_PATH_SAME = frozenset({"os.path.abspath", "os.path.realpath", "os.path.normpath"})


class _SysPathEdit(NamedTuple):
    """One ``sys.path.insert(position, directory)`` (``position`` an int) or
    ``sys.path.append(directory)`` (``position`` ``None``) a file's own
    module-level code makes, the directory absolute and inside the tree."""

    position: int | None
    directory: Path


def _sys_path_edits(
    tree: ast.AST,
    py_file: Path,
    repo_root: Path,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    unread: "Counter[str] | None" = None,
) -> list[_SysPathEdit]:
    """The directories ``py_file``'s own module-level code puts on
    ``sys.path``, in the order the statements run (ADR-0064: a path the file
    itself adds is the language's own evidence of where its imports load).

    A statement is read when it is ``sys.path.insert(<int>, X)`` or
    ``sys.path.append(X)`` at module level (also inside a module-level ``if``,
    ``try``, ``with`` or ``for``, which run with the module), and ``X`` is a
    STATIC path expression: one this small evaluator computes from the file's
    own location and constants, with no call it cannot evaluate:

    - ``__file__`` (the file's absolute path) and string constants;
    - ``Path(x)`` / ``pathlib.Path(x)`` (named as the file's imports bind them),
      ``.parent``, ``.parents[n]``, ``.resolve()``, ``.absolute()``, ``p / "a"``
      and ``p / "a/b"``;
    - ``str(x)``, ``os.fspath(x)``, ``os.path.join(...)``, ``os.path.dirname``,
      ``os.path.abspath`` / ``realpath`` / ``normpath`` (``import os``);
    - a module-level NAME assigned exactly once, from such an expression, before
      the statement that reads it.

    The result must be an absolute directory inside the repository. Not read,
    and counted in ``unread`` by form (a measurement passes it): an insert in a
    function or class body (it runs only if called), a position that is not an
    integer constant, a name assigned more than once or from something else, any
    other call (``spec["src"]``, ``sys.argv[1]``, an environment variable), a
    relative string (its meaning is the working directory's), a directory
    outside the tree. ``.resolve()`` is taken as normalising the path, not
    following links: the tree is read as its files are found.
    """
    if unread is None:
        unread = Counter()
    canonical: dict[str, str] = {
        local: f"{module}.{original}" for local, (module, original) in imports.items()
    }
    canonical.update(module_imports)

    def dotted_name(node: ast.expr) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        head = canonical.get(node.id, node.id)
        return ".".join([head, *reversed(parts)])

    env: dict[str, "PurePath | str"] = {}

    def value(node: ast.expr) -> "PurePath | str | None":
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return str(py_file) if node.id == "__file__" else env.get(node.id)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            base = value(node.value)
            return base.parent if isinstance(base, PurePath) else None
        if (
            isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents" and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, int)
        ):
            base = value(node.value.value)
            if isinstance(base, PurePath) and 0 <= node.slice.value < len(base.parents):
                return base.parents[node.slice.value]
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = value(node.left), value(node.right)
            if isinstance(left, PurePath) and right is not None:
                return left / right
            return None
        if isinstance(node, ast.Call) and not node.keywords:
            return call_value(node)
        return None

    def call_value(node: ast.Call) -> "PurePath | str | None":
        func = node.func
        if (
            isinstance(func, ast.Attribute) and func.attr in ("resolve", "absolute")
            and not node.args
        ):
            base = value(func.value)
            return PurePath(os.path.normpath(base)) if isinstance(base, PurePath) else None
        name = dotted_name(func)
        args = [value(a) for a in node.args]
        if name is None or any(a is None for a in args):
            return None
        if name in _PATH_CONSTRUCTORS and len(args) == 1:
            return PurePath(args[0])
        if name in _PATH_STRING_CALLS and len(args) == 1:
            return str(args[0])
        if name == "os.path.join" and args:
            return os.path.join(*(str(a) for a in args))
        if name == "os.path.dirname" and len(args) == 1:
            return os.path.dirname(str(args[0]))
        if name in _OS_PATH_SAME and len(args) == 1:
            return os.path.normpath(str(args[0]))
        return None

    module_level: list[ast.stmt] = []

    def collect(body: list[ast.stmt]) -> None:
        for stmt in body:
            module_level.append(stmt)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for field_name in ("body", "orelse", "finalbody"):
                collect(getattr(stmt, field_name, None) or [])
            for handler in getattr(stmt, "handlers", None) or []:
                collect(handler.body)

    collect(tree.body if isinstance(tree, ast.Module) else [])
    assigned: Counter[str] = Counter()
    for stmt in module_level:
        targets = (
            stmt.targets if isinstance(stmt, ast.Assign)
            else [stmt.target] if isinstance(stmt, (ast.AnnAssign, ast.AugAssign))
            else []
        )
        for target in targets:
            for name_node in ast.walk(target):
                if isinstance(name_node, ast.Name):
                    assigned[name_node.id] += 1

    def sys_path_call(node: ast.AST) -> ast.Call | None:
        if (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("insert", "append")
            and dotted_name(node.func.value) == "sys.path"
        ):
            return node
        return None

    edits: list[_SysPathEdit] = []
    top_calls: set[int] = set()
    for stmt in module_level:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if (
            isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None
        ):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                name = targets[0].id
                found = value(stmt.value) if assigned[name] == 1 else None
                if found is not None:
                    env[name] = found
            continue
        call = sys_path_call(stmt.value) if isinstance(stmt, ast.Expr) else None
        if call is None:
            continue
        top_calls.add(id(call))
        position: int | None = None
        assert isinstance(call.func, ast.Attribute)
        if call.func.attr == "insert":
            first = call.args[0] if len(call.args) == 2 else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, int)):
                unread["position not an integer constant"] += 1
                continue
            position = first.value
        elif len(call.args) != 1:
            unread["not a static path expression"] += 1
            continue
        written = call.args[-1]
        found = value(written)
        if found is None:
            names = {n.id for n in ast.walk(written) if isinstance(n, ast.Name)}
            unread[
                "a name assigned more than once" if any(assigned[n] > 1 for n in names)
                else "not a static path expression"
            ] += 1
            continue
        directory = Path(os.path.normpath(str(found)))
        if not directory.is_absolute():
            unread["a relative string (the working directory's)"] += 1
        elif directory != repo_root and repo_root not in directory.parents:
            unread["outside the tree"] += 1
        else:
            edits.append(_SysPathEdit(position, directory))
    for node in walk_module(tree):
        if sys_path_call(node) is not None and id(node) not in top_calls:
            unread["in a function or class body, or inside an expression"] += 1
    return edits


class _ModuleFiles:
    """Which file of the tree a dotted module names, by Python's own rule
    (ADR-0064: an import names a FILE, exactly, or nothing of the tree).

    Python takes a module from the first entry of ``sys.path`` that holds it.
    The analyzer models the entries it can know, and only those:

    1. the directory the importer's own run puts first
       (``_importer_sys_path_dir``: pytest's ``prepend`` basedir for a test
       file, a script's own directory);
    2. for a file of a test tree, the directories pytest is configured to
       put on the path (``[tool.pytest.ini_options] pythonpath`` of each
       ``pyproject.toml`` from the file's directory up to the root), nearest
       first;
    3. the module roots, one entry: the deepest source root that covers the
       file (``_module_name_from_path``), every directory named ``src`` above
       it (a namespace package under ``src/`` is not detected as a source
       root there), and the repository root. ``pkg/__init__.py`` is also
       ``pkg``;
    4. the directories the importer's OWN module-level code adds
       (``_sys_path_edits``), applied to the list 1-3 in the order its
       statements run, as Python applies them: ``sys.path.insert(n, d)``
       puts ``d`` at index ``n`` of that list (``insert(0, ..)`` before the
       script's own directory), ``sys.path.append(d)`` after every entry.

    5. when NO entry above holds the module: the importer's own directory and
       each directory above it up to the repository root, nearest first
       (ADR-0064, open question 4). This entry is not Python's: it stands
       for a path the files do not state. A program started with
       ``PYTHONPATH`` set (API tests in a package whose files ``import
       base``, their sibling), or a script run from
       inside a directory that is also a package (``from utils.misc import
       x`` under the script's directory) imports a neighbour by a name no
       modelled entry gives. The evidence is that the file is there and
       nothing else can answer; so a standard-library module and a
       dependency the project declares (``py_deps``: the ``pyproject.toml``
       tables; ``requirements.txt`` and ``setup.py`` are not read) are never
       asked of it. The hazard that remains is an UNDECLARED library whose
       name a nearby file shares.

    A module is the file the FIRST entry holding one gives, as Python takes
    it: in a directory entry ``d/m/__init__.py`` before ``d/m.py``. Only the
    roots entry can hold two files of one module name (two ``src``
    directories each holding ``pkg/util.py``): a TIE, the module names no
    file and nothing is bound through it. A file's own ``sys.path`` edits
    apply to its own imports only, not to the modules it imports, although
    they run in the same interpreter: a module imported by two scripts that
    add different directories has no one load path, and the edits of the
    file that imported it first are not known here. A module that names no
    file is a library's, and nothing in the tree is bound to it, however
    many in-tree modules END with its name: a dotted-suffix match would bind
    ``from app.crud import X`` to ``backend.app.crud`` and ``from json import
    dumps`` to an in-tree ``pkg/json.py`` alike.

    A name asked of a module is the declaration the file makes of it (its
    module-level registry key), else the name the file itself imports under
    that name, followed to where it is declared (``from .impl import Thing``
    in ``pkg/__init__.py``; a facade module's ``from .tier import parse``).
    The run-wide ``global_symbols`` registry (last file registered wins) is
    not read for a bind. Not modelled: ``sys.path`` changed by code the
    evaluator does not read (``_sys_path_edits``), ``.pth`` files,
    ``PYTHONPATH`` itself (rule 5 answers for it without reading it),
    ``setup.cfg`` / ``pytest.ini`` pytest settings.
    """

    def __init__(
        self,
        analyses: "dict[Path, FileAnalysis]",
        repo_root: Path,
        source_roots: list[Path],
        module_to_file_id: dict[str, str],
        declared_modules: frozenset[str] = frozenset(),
    ) -> None:
        self.analyses = analyses
        self.repo_root = repo_root
        self._declared_modules = declared_modules
        # Read here, once for the table: ``load_catalog`` reads its files on
        # every call, and ``_started_from_outside`` is asked for every lookup
        # of a module no path entry holds (each library module a file names).
        from hypergumbo_core.io_boundary import load_catalog
        self._is_stdlib_module = load_catalog("python").is_stdlib_module
        self.module_of: dict[Path, str] = {}
        self._files_by_module: dict[str, list[Path]] = {}
        self._sys_dir: dict[Path, str | None] = {}
        self._pytest_dirs: dict[Path, tuple[Path, ...]] = {}
        self._edits: dict[Path, list[_SysPathEdit]] = {}
        self._entries: dict[Path, list[tuple[str, Path | None]]] = {}
        for py_file, analysis in analyses.items():
            module_name = _module_name_from_path(py_file, repo_root, source_roots)
            self.module_of[py_file] = module_name
            names = [module_name]
            # A ``src`` directory is a root whether or not what it holds is a
            # regular package: ``src/poetry/`` with no ``__init__.py`` is the
            # namespace package ``poetry`` once ``src`` is installed.
            try:
                rel_parts = py_file.relative_to(repo_root).parts
            except ValueError:  # pragma: no cover - every analysed file is under the root
                rel_parts = ()
            names += [
                ".".join(rel_parts[i + 1:]).removesuffix(".py")
                for i, part in enumerate(rel_parts[:-1]) if part == "src"
            ]
            names.append(".".join(rel_parts).removesuffix(".py"))
            for name in list(names):
                if name.endswith(".__init__"):
                    names.append(name.rsplit(".__init__", 1)[0])
            for name in dict.fromkeys(names):
                if name:
                    self._files_by_module.setdefault(name, []).append(py_file)
            tree = analysis.tree if isinstance(analysis.tree, ast.Module) else None
            self._sys_dir[py_file] = (
                _importer_sys_path_dir(module_name, tree, module_to_file_id)
                if tree is not None else None
            )
            if tree is not None:
                self._edits[py_file] = _sys_path_edits(
                    tree, py_file, repo_root, analysis.imports, analysis.module_imports,
                )

    def rel(self, py_file: Path) -> str:
        """``py_file`` spelled as its symbols' ``path`` is once the run
        relativises it: the name a table binding gives a module."""
        try:
            return py_file.relative_to(self.repo_root).as_posix()
        except ValueError:  # pragma: no cover - every analysed file is under the root
            return py_file.as_posix()

    def _pytest_pythonpath(self, directory: Path) -> tuple[Path, ...]:
        """The ``pythonpath`` entries of the pytest settings in the
        ``pyproject.toml`` files of ``directory`` and of every directory above
        it up to the root, nearest first."""
        if directory in self._pytest_dirs:
            return self._pytest_dirs[directory]
        from hypergumbo_lang_mainstream.py_deps import _load_pyproject

        found: list[Path] = []
        config = _load_pyproject(directory / "pyproject.toml") or {}
        entries = config.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("pythonpath", [])
        if isinstance(entries, str):
            entries = [entries]
        found += [directory / entry for entry in entries if isinstance(entry, str)]
        if directory != self.repo_root and self.repo_root in directory.parents:
            found += self._pytest_pythonpath(directory.parent)
        self._pytest_dirs[directory] = tuple(found)
        return self._pytest_dirs[directory]

    def entries(self, importer: Path) -> list[tuple[str, Path | None]]:
        """``importer``'s modelled ``sys.path``, first entry first: ``("sys_dir",
        None)``, ``("dir", d)``, ``("roots", None)`` (see the class docstring)."""
        if importer in self._entries:
            return self._entries[importer]
        entries: list[tuple[str, Path | None]] = []
        if self._sys_dir.get(importer):
            entries.append(("sys_dir", None))
        if _in_test_tree(importer, self.repo_root):
            entries += [("dir", d) for d in self._pytest_pythonpath(importer.parent)]
        entries.append(("roots", None))
        for edit in self._edits.get(importer, ()):
            if edit.position is None:
                entries.append(("dir", edit.directory))
            else:
                entries.insert(edit.position, ("dir", edit.directory))
        self._entries[importer] = entries
        return entries

    def matches(self, module: str, importer: Path) -> list[list[Path]]:
        """The files ``module`` names under each entry of ``importer``'s path
        that holds one, in path order; only the first counts."""
        relative = Path(*module.split("."))
        out: list[list[Path]] = []
        for kind, directory in self.entries(importer):
            if kind == "sys_dir":
                found = list(self._files_by_module.get(f"{self._sys_dir[importer]}.{module}", ()))
            elif kind == "roots":
                found = list(self._files_by_module.get(module, ()))
            else:
                assert directory is not None
                found = self._in_directory(directory, relative)
            if found:
                out.append(found)
        if not out and self._started_from_outside(module):
            for directory in self._ancestors(importer):
                found = self._in_directory(directory, relative)
                if found:
                    return [found]
        return out

    def _in_directory(self, directory: Path, relative: Path) -> list[Path]:
        """The file a directory on the path gives for a module: the package
        ``relative/__init__.py`` before the module ``relative.py``."""
        return [
            c for c in (directory / relative / "__init__.py", directory / relative.with_suffix(".py"))
            if c in self.analyses
        ][:1]

    def _started_from_outside(self, module: str) -> bool:
        """May ``module``, which no modelled entry holds, be a file near the
        importer (the class docstring's last rule)? Not when its top-level
        name is the standard library's or a dependency the project declares:
        that module is installed, wherever a namesake file lies."""
        top = module.split(".", 1)[0]
        if top in self._declared_modules:
            return False
        return not self._is_stdlib_module(top)

    def _ancestors(self, importer: Path) -> list[Path]:
        """``importer``'s directory, then each directory above it up to the
        repository root."""
        return [d for d in importer.parents if d == self.repo_root or self.repo_root in d.parents]

    def file_for(self, module: str, importer: Path) -> Path | None:
        """The one file ``module`` names from ``importer``, or ``None`` (a
        library's module, or a tie)."""
        if not module:
            return None
        found = self.matches(module, importer)
        return found[0][0] if found and len(found[0]) == 1 else None

    def symbol(
        self, module: str, name: str, importer: Path, depth: int = 0,
    ) -> Symbol | None:
        """The declaration ``name`` of ``module`` means from ``importer``."""
        py_file = self.file_for(module, importer)
        if py_file is None or name == "<module>":
            return None
        analysis = self.analyses[py_file]
        declared = analysis.symbol_by_name.get(name)
        if declared is not None:
            return declared
        passed_on = analysis.imports.get(name)
        if passed_on is None or depth >= _REEXPORT_DEPTH:
            return None
        return self.symbol(passed_on[0], passed_on[1], py_file, depth + 1)


class _ImportedFileResolver(SymbolResolver):
    """The module lookup of ONE importing file's calls: ``lookup`` asks
    ``_ModuleFiles`` (the exact file the import names), never the dotted
    suffix match of the shared resolver. ``module_in_tree`` is not a bind
    (it decides whether a receiver path is spelled into an unresolved
    stub) and stays the shared resolver's."""

    def __init__(
        self, modules: _ModuleFiles, importer: Path, shared: SymbolResolver,
    ) -> None:
        super().__init__(shared.registry)
        self._modules = modules
        self._importer = importer
        self._shared = shared

    def lookup(
        self,
        module: str,
        name: str,
        *,
        path_hints: dict[str, str] | None = None,
        allow_suffix: bool = True,
        allow_ambiguous: bool = False,
    ) -> LookupResult:
        return LookupResult(symbol=self._modules.symbol(module, name, self._importer))

    def module_in_tree(self, module: str) -> bool:
        return self._shared.module_in_tree(module)


def _import_scope(
    py_file: Path, analysis: "FileAnalysis", modules: _ModuleFiles,
    counts: Counter[str] | None = None,
) -> ImportScope:
    """What the file's imports bind, for the shared call resolution
    (ADR-0064, piece b): a table of FILES (``module_kind=MODULES_ARE_FILES``),
    every module spelled as the repository-relative path of the file
    ``_ModuleFiles`` says the import names. An import of a module that names
    no file of the tree (a library, a tie) is not recorded.

    - ``import a.b`` binds ``a`` and makes ``a.b`` reachable through it:
      ``add_namespace`` of each of ``a`` and ``a.b`` that names a file, under
      its dotted spelling (the owner of ``a.b.f()`` is looked up whole; the
      analyzer's map holds ``a.b`` and ``a`` for it);
      ``import a.b as c``: ``add_namespace(<a.b>, "c")``.
    - ``from a import f [as g]``: a module of the tree (``a/f.py``,
      ``a/f/__init__.py``) that ``a`` itself does not declare or import as
      ``f`` is a namespace binding of that file; otherwise
      ``add_named(<a>, "f", "g")``. What an ``__init__.py`` imports and passes
      on is recorded the same way: the shared lookup reads a file's own named
      imports when it follows a name through it.
    - ``from a import *``: ``add_wildcard`` with ``a``'s ``__all__`` when it
      is a literal list, else ``add_open_wildcard``.
    - Relative imports are resolved against the file's own module name
      (``_resolve_relative_import``), as the analyzer's own maps are.
    - The named and namespace bindings are read from the analyzer's own
      file-wide maps (``_extract_scoped_imports``): the imports outside
      functions, and a function-local import whose name means one thing in the
      whole file. A name some function imports with another meaning binds
      nothing in the table, as a library's import does.

    ``counts``, when given (a measurement), is told per module looked up:
    ``recorded``, ``library`` (names no file), ``tie`` (several files),
    ``several_entries`` (two entries of the importer's path hold different
    files of it; the first is taken), ``relative_unresolved`` (a relative
    import above the top-level module).
    """
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    importing_module = modules.module_of[py_file]
    if counts is None:
        counts = Counter()

    def file_of(module: str) -> Path | None:
        found = modules.matches(module, py_file)
        if len({f for files in found for f in files}) > len(found[0] if found else ()):
            counts["several_entries"] += 1
        if found and len(found[0]) > 1:
            counts["tie"] += 1
        return found[0][0] if found and len(found[0]) == 1 else None

    # The names: the analyzer's own file-wide maps, less every name a function
    # imports for itself with another meaning. The table is one per file, so
    # it never says in-tree where the analyzer says library in some function
    # (a function-local ``from tree_sitter_language_pack import get_language``
    # under a module-level ``from ..taxonomy import get_language``): such a
    # name binds nothing in it, as a library's does.
    rebound: set[str] = set()
    for own_symbols, own_modules in analysis.own_imports_by_func_id.values():
        rebound.update(
            name for name, symbol_value in own_symbols.items()
            if analysis.imports.get(name) != symbol_value
        )
        rebound.update(
            name for name, module_value in own_modules.items()
            if analysis.module_imports.get(name) != module_value
        )
    for alias, module in analysis.module_imports.items():
        if alias in rebound:
            continue
        target = file_of(module)
        counts["recorded" if target else "library"] += 1
        if target is not None:
            scope.add_namespace(modules.rel(target), alias)
    for local, (module, original) in analysis.imports.items():
        if original == "*" or local in rebound:
            continue
        target = file_of(module)
        # ``from a import f`` is the attribute ``f`` of ``a`` when ``a`` has
        # one, else the submodule ``a.f`` (Python's order).
        submodule = (
            file_of(f"{module}.{original}")
            if target is None or modules.symbol(module, original, py_file) is None
            else None
        )
        if submodule is not None:
            scope.add_namespace(modules.rel(submodule), local)
            counts["recorded"] += 1
            continue
        counts["recorded" if target else "library"] += 1
        if target is not None:
            scope.add_named(modules.rel(target), original, alias=local)
    # The star imports, every one of them (the maps keep only the last ``*``).
    tree = analysis.tree if analysis.tree is not None else ast.Module(body=[], type_ignores=[])
    for node in walk_module(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _resolve_relative_import(node.module, node.level, importing_module)
        if not module:
            counts["relative_unresolved"] += 1
            continue
        if not any(alias.name == "*" for alias in node.names):
            continue
        target = file_of(module)
        counts["recorded" if target else "library"] += 1
        if target is None:
            continue
        target_tree = modules.analyses[target].tree
        exports = (
            _extract_module_all(target_tree)
            if isinstance(target_tree, ast.Module) else None
        )
        if exports is not None:
            scope.add_wildcard(modules.rel(target), sorted(exports))
        else:
            scope.add_open_wildcard(modules.rel(target))
    return scope


def _extract_import_edges(
    tree: ast.AST,
    file_path: str,
    importing_module: str,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None" = None,
    *,
    module_to_file_id: dict[str, str],
    run_id: str,
) -> list[Edge]:
    """Extract import edges from AST.

    Creates edges from the importing file to the imported symbols/modules.
    For 'from X import Y', links to the resolved symbol if known, else to module.
    For 'import X', links to the module.

    When an import names an in-tree MODULE rather than a
    resolvable symbol, the edge dst is the module's first-party file-anchor node
    (looked up in ``module_to_file_id``) instead of a dangling ExternalRef that
    would collapse to a phantom ``external_symbol`` boundary node. Genuine
    third-party modules are absent from the map, so they keep their ExternalRef
    (INV-nuzas).

    Args:
        tree: The parsed AST
        file_path: Path to the importing file
        importing_module: The fully qualified name of the importing module
        global_symbols: Map of (module, name) -> Symbol for cross-file resolution
        resolver: Optional SymbolResolver for efficient cross-file lookups
        module_to_file_id: Map of in-tree dotted module name -> file-anchor id
            (package names included for ``__init__.py``); empty when the repo has
            no analyzable in-tree modules.

    Returns list of import edges.
    """
    edges = []
    file_id = _make_file_id(file_path)
    sys_path_dir = _importer_sys_path_dir(importing_module, tree, module_to_file_id)

    def beside_importer(module: str) -> str | None:
        """INV-tugim: the in-tree file ``module`` names in the importer's own
        sys.path directory, if its run has one below the source root."""
        if sys_path_dir is None:
            return None
        return module_to_file_id.get(f"{sys_path_dir}.{module}")

    for node in walk_module(tree):
        # Handle 'from X import Y, Z' style imports
        if isinstance(node, ast.ImportFrom):
            resolved_module = _resolve_relative_import(
                node.module, node.level, importing_module
            )
            if resolved_module:
                for alias in node.names:
                    # Try to find the symbol in our global table (with suffix matching)
                    symbol = _lookup_symbol_by_module(
                        global_symbols, resolved_module, alias.name, resolver=resolver
                    )
                    dst_ref: ExternalRef | None
                    if symbol:
                        dst_id: str = symbol.id
                        # Internal target — Symbol ID is the canonical id; no ExternalRef.
                        dst_ref = None
                    elif (
                        in_repo_fid := (
                            # `from PKG import SUBMOD` where SUBMOD is
                            # an in-tree submodule (not a symbol), or `from MOD
                            # import X` where MOD is in-tree but X was not pinned
                            # as a symbol. Resolve to the in-tree file node so the
                            # edge does not dangle to a phantom external twin.
                            module_to_file_id.get(f"{resolved_module}.{alias.name}")
                            or module_to_file_id.get(resolved_module)
                            # INV-tugim: an absolute import of a module beside
                            # the importer (its sys.path directory).
                            or (
                                beside_importer(f"{resolved_module}.{alias.name}")
                                or beside_importer(resolved_module)
                                if node.level == 0 else None
                            )
                        )
                    ) is not None:
                        dst_id = in_repo_fid
                        dst_ref = None
                    else:
                        # External symbol - create a reference ID
                        dst_id = f"python:{resolved_module}:0-0:{alias.name}:symbol"
                        dst_ref = ExternalRef(
                            lang="python",
                            module_path=resolved_module,
                            name=alias.name,
                        )

                    edges.append(Edge.create(
                        src=file_id,
                        dst=dst_id,
                        edge_type="imports",
                        line=node.lineno,
                        evidence_type="ast_import",
                        dst_ref=dst_ref,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))

        # Handle 'import X' and 'import X as Y' style imports
        elif isinstance(node, ast.Import):
            for alias in node.names:
                module_name = alias.name
                # `import pkg.sub.mod` of an in-tree module resolves
                # to its first-party file-anchor node; otherwise it stays an
                # external module reference.
                # INV-tugim: or a module beside the importer, reached through
                # its own sys.path directory.
                in_repo_fid = (
                    module_to_file_id.get(module_name) or beside_importer(module_name)
                )
                import_dst_ref: ExternalRef | None
                if in_repo_fid is not None:
                    dst_id = in_repo_fid
                    import_dst_ref = None
                else:
                    dst_id = _make_module_id(module_name)
                    import_dst_ref = ExternalRef(
                        lang="python",
                        module_path=module_name,
                        name=module_name,
                    )
                edges.append(Edge.create(
                    src=file_id,
                    dst=dst_id,
                    edge_type="imports",
                    line=node.lineno,
                    evidence_type="ast_import",
                    dst_ref=import_dst_ref,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

    return edges


def _resolve_base_class(
    base_name: str,
    child_sym: Symbol,
    class_by_name: dict[str, list[Symbol]],
    sym_file_imports: dict[str, dict[str, tuple[str, str]]],
    module_files: "_ModuleFiles",
    import_scopes: Mapping[str, ImportScope],
) -> Symbol | None:
    """The class a bare base name of ``child_sym`` means, by Python's rule
    for a name in a module's global scope, or ``None`` (ADR-0064):

    1. a class of that name declared in the child's own file (one; two are
       a tie);
    2. else the class the file's import of that name binds
       (``from m import Base [as B]``): the exact file the import names
       (``_ModuleFiles``), the name followed through what that file passes on;
    3. else the one class of that name declared in the files the child's
       file star-imports (``from m import *``; two are a tie).

    A class elsewhere in the repository that merely has the name is not the
    base: the name with ONE holder run-wide, the candidate whose path ends
    with the import's module path and the first candidate by id are not
    evidence the language reads. A base found by none of the three is left
    to the caller (an external base, or no edge).
    """
    candidates = class_by_name.get(base_name, [])
    child_path = child_sym.path or ""
    same_file = [c for c in candidates if c.path == child_path]
    if same_file:
        return same_file[0] if len(same_file) == 1 else None
    importer = Path(child_path)
    binding = sym_file_imports.get(child_sym.id, {}).get(base_name)
    if binding is not None:
        found = module_files.symbol(binding[0], binding[1], importer)
        return found if found is not None and found.kind == "class" else None
    scope = import_scopes.get(child_path)
    starred = set(scope.passed_on_modules) if scope is not None else set()
    supplied = [
        c for c in candidates if module_files.rel(Path(c.path)) in starred
    ]
    return supplied[0] if len(supplied) == 1 else None


def _base_module_is_in_tree(
    module_path: str,
    submodule_name: str,
    intree_modules: frozenset[str],
) -> bool:
    """Return True if ``module_path`` (or ``module_path.submodule_name``) names an
    in-tree module.

    Mirrors the import-edge resolver's in-tree test (``_extract_import_edges``),
    but also accepts a module path that carries extra LEADING segments beyond the
    key form: ``module_to_file_id`` keys are source-root-relative
    (``_module_name_from_path``), so a path spelled with a prefix above the source
    root (``src.pkg.mod`` against the key ``pkg.mod``) matches through one of its
    dotted suffixes.

    Biases to True on any suffix hit by design: a false positive merely DROPS an
    external ``extends`` edge (a small recall loss), whereas a false negative
    would mint a workspace-prefixed phantom ``external_symbol`` — the
    INV-nuzas failure this guard exists to prevent.
    """
    if module_path in intree_modules:
        return True
    if f"{module_path}.{submodule_name}" in intree_modules:
        return True
    parts = module_path.split(".")
    for i in range(1, len(parts)):
        if ".".join(parts[i:]) in intree_modules:
            return True
    return False


def _module_key_suffixes(intree_modules: frozenset[str]) -> frozenset[str]:
    """Every dotted suffix of TWO OR MORE segments of every in-tree module key.

    ``tests.admin_scripts.tests`` contributes itself and ``admin_scripts.tests``
    (not ``tests``). Feeds the source-root-mismatch arm of
    :func:`_import_target_in_tree`.
    """
    out: set[str] = set()
    for key in intree_modules:
        parts = key.split(".")
        for i in range(len(parts) - 1):
            out.add(".".join(parts[i:]))
    return frozenset(out)


def _candidate_module_matches(cand: Symbol, module: str) -> bool:
    """True if ``cand``'s file is the module ``module`` names, by path suffix.

    ``tests/basic/models.py`` matches ``models`` and ``basic.models``;
    ``pkg/sub/__init__.py`` matches ``pkg.sub``. A dot boundary is required:
    ``mymodels.py`` does not match ``models``.
    """
    path = (cand.path or "").replace("\\", "/")
    stem = path[:-3] if path.endswith(".py") else path
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    dotted = stem.replace("/", ".")
    return dotted == module or dotted.endswith("." + module)


def _import_target_in_tree(
    module: str,
    name: str,
    intree_modules: frozenset[str],
    intree_module_suffixes: frozenset[str],
    name_candidates: list[Symbol],
) -> bool:
    """True if the import-qualified base ``module.name`` lies in the tree.

    A ``False`` here makes the base EXTERNAL, so every test below biases to
    ``True`` (a wrong ``True`` only falls back to name-based resolution; a
    wrong ``False`` mints a workspace-prefixed phantom, INV-nuzas, and drops a
    resolved edge). See WI-ratid. Any one is sufficient:

    1. :func:`_base_module_is_in_tree` on the full module path -- the guard the
       from-imported external base also uses (exact key, ``module.name``
       key, or a dotted suffix of the module path, for a path spelled with a
       prefix above the source root).
    2. A dotted prefix of the module path (the full path included) is exactly
       an in-tree key. An import need not name a module: ``from pkg.ser import
       OrderSerializer`` + ``class Meta(OrderSerializer.Meta)`` qualifies to
       ``pkg.ser.OrderSerializer.Meta``, whose "module" part
       ``pkg.ser.OrderSerializer`` is a CLASS of the in-tree module ``pkg.ser``.
    3. A prefix of TWO OR MORE segments is a suffix of an in-tree key: the
       import names the module in a form rooted below the detected source
       root. Django's tests import ``from admin_scripts.tests import
       AdminScriptTestCase`` (``tests/`` is on ``sys.path`` at run time) while
       the key is ``tests.admin_scripts.tests``. One segment is NOT enough:
       ``html`` (of the stdlib ``html.parser``) is a suffix of the in-tree
       ``django.utils.html``.
    4. An in-tree class named ``name`` lives in a file whose dotted path ends
       with the module path (:func:`_candidate_module_matches`): the
       one-segment form of 3, decided by the class rather than by any module
       of that name (``from models import Article`` with ``tests/basic/models.py``).
    """
    if _base_module_is_in_tree(module, name, intree_modules):
        return True
    parts = module.split(".")
    for i in range(1, len(parts) + 1):
        prefix = ".".join(parts[:i])
        if prefix in intree_modules:
            return True
        if i >= 2 and prefix in intree_module_suffixes:
            return True
    return any(_candidate_module_matches(c, module) for c in name_candidates)


def _import_qualified_base(
    base_name: str,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> tuple[str, str] | None:
    """The ``(module, class name)`` a base expression names THROUGH AN IMPORT.

    The base expression's ROOT (``unittest`` in ``unittest.TestCase``,
    ``TestCase`` in a bare ``TestCase``) is looked up in this file's import
    bindings via :func:`_import_binding_for`; the rest of the dotted path is
    appended to what it is bound to (WI-ratid). So:

    * ``import unittest`` + ``unittest.TestCase`` -> ``("unittest", "TestCase")``
    * ``import unittest as ut`` + ``ut.TestCase`` -> ``("unittest", "TestCase")``
    * ``from django.db import models`` + ``models.Model`` ->
      ``("django.db.models", "Model")``
    * ``from unittest import TestCase as UTC`` + ``UTC`` ->
      ``("unittest", "TestCase")``

    Returns ``None`` when the root is not import-bound (a builtin, a class of
    this file, ``Outer.Inner``) or when the binding names a bare module with
    no class segment (``import abc`` + ``class C(abc)``).
    """
    root, _, rest = base_name.partition(".")
    bound = _import_binding_for(root, imports, module_imports)
    if bound is None:
        return None
    qualified = f"{bound}.{rest}" if rest else bound
    module, _, name = qualified.rpartition(".")
    if not module:
        return None
    return module, name


def _extract_inheritance_edges(
    symbols: list[Symbol],
    class_by_name: dict[str, list[Symbol]],
    sym_file_imports: dict[str, dict[str, tuple[str, str]]],
    run: AnalysisRun,
    module_to_file_id: dict[str, str],
    sym_file_module_imports: dict[str, dict[str, str]],
    module_files: "_ModuleFiles",
    import_scopes: Mapping[str, ImportScope],
) -> list[Edge]:
    """Extract extends edges from class inheritance.

    For each class with base_classes metadata, creates extends edges to
    base classes. First-party bases resolve to their in-repo class node; a base
    that resolves to no first-party class (an external/stdlib base like ``Enum``,
    ``Exception``, ``Protocol``) gets an UNRESOLVED-EXTERNAL fallback edge
    (WI-jubag) rather than being dropped by omission — as the JS/TS analyzer
    does (WI-dutov). Resolved edges enable the type hierarchy linker to
    create dispatches_to edges for polymorphic dispatch; the external edges keep
    the type hierarchy honest ("what is this a subclass of" does not answer
    "nothing" for a class whose bases are all external).

    A bare base name means the class Python's global scope gives it: one of
    the child's own file, the one its import binds (the exact file the import
    names), or the one a star-import supplies (``_resolve_base_class``). A
    namesake elsewhere in the repository is never taken for it: with two
    candidates, or with a name nothing in the file binds, there is no edge to
    an in-repo class (ADR-0064).

    A base named THROUGH AN IMPORT (bare ``TestCase`` from ``from unittest
    import TestCase``, or dotted ``unittest.TestCase`` / ``models.Model``) is
    first resolved through the file's import bindings
    (``_import_qualified_base``). If the module it names is not in the tree, the
    base is external -- a module-qualified unresolved edge with an
    ``ExternalRef`` -- and is never bound to an in-repo class that merely shares
    its last name segment (WI-ratid). The core inheritance linker does not
    re-resolve a base this function classified that way.

    Args:
        symbols: All extracted symbols
        class_by_name: Multi-value lookup: class name -> list of Symbol candidates
        sym_file_imports: Maps symbol ID -> file-level imports dict
            (imported local name -> (module_name, original_name))
        run: Current analysis run for provenance
        module_to_file_id: in-tree dotted module name -> file-anchor id; used to
            guard the external fallback so a not-yet-extracted IN-TREE base is
            dropped rather than minted as a workspace-prefixed phantom (INV-nuzas).
        sym_file_module_imports: Maps symbol ID -> file-level ``import X [as Y]``
            bindings (local alias -> module name); with ``sym_file_imports`` it
            names the module a base expression's root is bound to.

    Returns:
        List of extends edges for inheritance relationships
    """
    edges: list[Edge] = []
    intree_modules = frozenset(module_to_file_id)
    intree_module_suffixes = _module_key_suffixes(intree_modules)

    for sym in symbols:
        if sym.kind != "class":
            continue

        base_classes = sym.meta.get("base_classes", []) if sym.meta else []
        if not base_classes:
            continue

        child_imports = sym_file_imports.get(sym.id, {})
        child_module_imports = sym_file_module_imports.get(sym.id, {})
        for base_class_name in base_classes:
            # Strip generics from base class name (e.g., "Generic[T]" -> "Generic").
            # A base that is a call expression (``class X(namedtuple(...))``)
            # is not in the list (``_base_class_names``): it names no class,
            # and an edge to it would be ``python:external:0-0::`` (WI-pusan).
            base_name = base_class_name.split("[")[0]

            # A base named THROUGH AN IMPORT of an out-of-tree module is
            # external, whatever in-repo class shares its last segment
            # (WI-ratid). The import is consulted FIRST because name-based
            # resolution would bind a dotted base (``unittest.TestCase``) by its
            # last segment to an in-repo class of that name -- inside Django,
            # Django's own ``TestCase``, an inheritance cycle that makes the C3
            # walk refuse every Django test class -- and would bind a bare
            # imported base to the only in-repo class of that name. A root
            # shadowed by another class of THIS file keeps the name-based
            # resolution below (conservative: the shadow's position is not
            # compared).
            root_name = base_name.split(".", 1)[0]
            root_shadowed = any(
                c.path == sym.path and c.id != sym.id
                for c in class_by_name.get(root_name, ())
            )
            imported_base = None if root_shadowed else _import_qualified_base(
                base_name, child_imports, child_module_imports,
            )
            if imported_base is not None and not _import_target_in_tree(
                imported_base[0], imported_base[1],
                intree_modules, intree_module_suffixes,
                class_by_name.get(imported_base[1], []),
            ):
                module_path, canonical = imported_base
                edges.append(Edge.create(
                    src=sym.id,
                    dst=f"python:{module_path}:0-0:{canonical}:unresolved",
                    edge_type="extends",
                    line=sym.span.start_line if sym.span else 0,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_extends",
                    is_resolved=False,
                    dst_ref=ExternalRef(
                        lang="python", module_path=module_path, name=canonical,
                    ),
                ))
                continue

            # Resolve to the correct base class, handling name collisions
            base_sym = _resolve_base_class(
                base_name, sym, class_by_name, sym_file_imports,
                module_files, import_scopes,
            )
            if base_sym is not None and base_sym.id != sym.id:
                edges.append(Edge.create(
                    src=sym.id,
                    dst=base_sym.id,
                    edge_type="extends",
                    line=sym.span.start_line if sym.span else 0,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_extends",
                ))
                continue
            if base_sym is not None:
                # base_sym.id == sym.id: a syntactically self-referential base
                # (``class Foo(Foo)`` — parseable though a runtime NameError).
                # Skip it so it does not fall through to the external fallback.
                continue

            # WI-jubag: the base resolves to no first-party class. Emit an
            # unresolved-external ``extends`` edge so external/stdlib bases are
            # represented rather than dropped. Confidence stays EVIDENCE-DERIVED
            # (ADR-0039): the extends DETECTION is AST-certain (0.95, same as a
            # resolved extends); ``is_resolved=False`` carries the unresolved
            # TARGET. An import-bound OUT-OF-TREE base was emitted above
            # (WI-ratid). What reaches here is in-tree or not import-bound.
            if "." in base_name:
                # A dotted base of an in-tree module (``pkg.mod.Base``) or with
                # a root no import binds (``Outer.Inner``): the core linker's
                # chokepoint resolves or externalizes it.
                continue

            if imported_base is not None:
                # Import-bound to an IN-TREE module but not resolved through
                # the import (an aliased import is resolved on its original
                # name by ``_resolve_base_class`` itself).
                # In-tree guard (INV-nuzas): a base imported from an in-tree module
                # that was simply not extracted as a class (a module-level
                # variable, a failed-parse file) must be DROPPED, not minted as a
                # workspace-prefixed phantom external.
                continue

            # Not imported: a builtin base (Exception, str, ValueError, ...).
            edges.append(Edge.create(
                src=sym.id,
                dst=f"python:external:0-0:{base_name}:unresolved",
                edge_type="extends",
                line=sym.span.start_line if sym.span else 0,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_extends",
                is_resolved=False,
            ))

    return edges


def _extract_file_analysis(
    py_file: Path,
    repo_root: Path | None = None,
    source_roots: list[Path] | None = None,
) -> tuple[FileAnalysis | None, str | None]:
    """Extract symbols and imports from a single file.

    Args:
        py_file: Path to the Python file
        repo_root: Repository root for resolving relative imports. If None,
                   relative imports won't be fully resolved.
        source_roots: For src/ layout projects, the source directories
                     (e.g., ``[repo/src]`` or per-package
                     ``[packages/A/src, packages/B/src]``). Used for correct
                     module name calculation.

    Returns (analysis, None) on success, or (None, reason) when the file
    cannot be parsed — the second tuple element carries the
    "<ExceptionType>: <msg>" reason so the orchestrator can route it into
    limits.failed_files (INV-buhur).
    """
    try:
        # utf-8-sig strips leading BOM; Python's own lexer does the same. INV-kitot.
        source = py_file.read_text(encoding="utf-8-sig")
        # Suppress SyntaxWarning from invalid escape sequences in analyzed code.
        # These warnings come from the target codebase, not hypergumbo.
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=SyntaxWarning)
            tree = ast.parse(source, filename=str(py_file))
    except (SyntaxError, UnicodeDecodeError, OSError) as e:
        # OSError covers PermissionError and transient I/O failures from
        # read_text() — e.g. a chmod-000 or root-owned file encountered
        # while scanning a tree. §17 / WI-madal: fail open — skip the
        # unreadable file and record the reason in limits.failed_files
        # rather than letting the exception escape and abort the whole run.
        # ast.parse() performs no I/O, so broadening here only newly catches
        # read errors, not anything from parsing.
        return None, f"{type(e).__name__}: {e}"
    # WI-palus: every annotation a stable id hashes is written through the
    # file's imports.
    with resolving_type_names(python_type_names(tree)):
        return _analyze_parsed_file(py_file, repo_root, source_roots, source, tree), None


#: What the first-pass cache did in this process: ``hit`` and ``miss`` counts
#: (tests read it; nothing else does).
PASS1_CACHE_STATS: Counter[str] = Counter()

#: The variable naming the first-pass cache directory; unset, nothing is
#: stored or loaded.
PASS1_CACHE_ENV = "HYPERGUMBO_PY_PASS1_CACHE"


def _pass1_key(py_file: Path, repo_root: Path | None,
               source_roots: list[Path] | None, data: bytes) -> str:
    """Everything a file's first pass reads: its bytes, its path, the repo
    root and source roots (they decide its module name and relative imports),
    and the analyzer identity (every analyzer package's code and catalogues,
    and the Python version)."""
    from hypergumbo_core.analyzer_identity import compute_analyzer_identity_hash

    digest = hashlib.sha256()
    for part in (compute_analyzer_identity_hash(), str(py_file), str(repo_root),
                 "\n".join(str(r) for r in source_roots or ())):
        digest.update(part.encode("utf-8", "surrogatepass"))
        digest.update(b"\0")
    digest.update(data)
    return digest.hexdigest()


def _extract_file_analysis_cached(
    py_file: Path,
    repo_root: Path | None,
    source_roots: list[Path] | None,
) -> tuple[FileAnalysis | None, str | None]:
    """:func:`_extract_file_analysis`, through the first-pass cache when
    ``HYPERGUMBO_PY_PASS1_CACHE`` names a directory (ADR-0068, WI-kukor).

    An entry is the file's :class:`FileAnalysis` pickled as the first pass
    left it, before the second pass mutates its symbols. The two tables keyed
    by AST node ids (``func_symbol_by_node_id``, ``class_symbol_by_node_id``)
    are stored by each node's position in ``ast.walk`` order and rebuilt
    against the loaded tree, whose nodes have new ids. A file that does not
    parse is never stored; an entry that does not load is a miss and is
    written again.
    """
    value = os.environ.get(PASS1_CACHE_ENV)
    if not value:
        return _extract_file_analysis(py_file, repo_root, source_roots)
    try:
        data = py_file.read_bytes()
    except OSError:
        return _extract_file_analysis(py_file, repo_root, source_roots)
    key = _pass1_key(py_file, repo_root, source_roots, data)
    entry = Path(value) / key[:2] / f"{key}.pickle"
    try:
        loaded, funcs, classes = pickle.loads(entry.read_bytes())  # noqa: S301 - own entries
        nodes = list(ast.walk(loaded.tree))
        loaded.func_symbol_by_node_id = {id(nodes[i]): sym for i, sym in funcs.items()}
        loaded.class_symbol_by_node_id = {id(nodes[i]): sym for i, sym in classes.items()}
    except Exception:  # a missing, damaged or foreign entry is a miss
        pass
    else:
        PASS1_CACHE_STATS["hit"] += 1
        return loaded, None
    PASS1_CACHE_STATS["miss"] += 1
    analysis, reason = _extract_file_analysis(py_file, repo_root, source_roots)
    if analysis is not None and analysis.tree is not None:
        order = {id(node): i for i, node in enumerate(walk_module(analysis.tree))}
        blob = pickle.dumps((
            dataclasses.replace(analysis, func_symbol_by_node_id={},
                                class_symbol_by_node_id={}),
            {order[k]: sym for k, sym in analysis.func_symbol_by_node_id.items()},
            {order[k]: sym for k, sym in analysis.class_symbol_by_node_id.items()},
        ), protocol=pickle.HIGHEST_PROTOCOL)
        entry.parent.mkdir(parents=True, exist_ok=True)
        partial = entry.with_name(f"{entry.name}.{os.getpid()}.tmp")
        partial.write_bytes(blob)
        os.replace(partial, entry)
    return analysis, reason


def _analyze_parsed_file(
    py_file: Path,
    repo_root: Path | None,
    source_roots: list[Path] | None,
    source: str,
    tree: ast.Module,
) -> FileAnalysis:
    """The symbols and imports of one parsed Python file
    (:func:`_extract_file_analysis`)."""
    symbols = []
    symbol_by_name: dict[str, Symbol] = {}

    # Compute the file's stable identity once up-front so top-level
    # ClassDef and untyped-function stable_ids can fold it in as their
    # containing identity. Without it, structurally-identical
    # classes/functions in different files would collapse to one stable_id
    # (INV-zudob). The repo-relative path matches the convention
    # used by ``make_file_stable_id`` elsewhere — see also the
    # ``file_name`` computation for the module Symbol below.
    file_relative_path = str(py_file)
    if repo_root is not None:
        try:
            file_relative_path = str(py_file.relative_to(repo_root))
        except ValueError:  # pragma: no cover - defensive
            pass
    file_containing_id = make_file_stable_id("python", file_relative_path)

    # Extract the module-level __all__ (if any) once up front so each
    # top-level Symbol extraction can decide is_exported without re-walking
    # the tree. None means "no __all__ found" → fall back to the
    # leading-underscore rule (WI-gipag).
    module_all = _extract_module_all(tree)

    # Emit the file pseudo-node as kind="file" with the canonical file-id
    # shape so the orchestrator file-symbol synthesizer dedups against it
    # (existing_ids check) and each file gets exactly ONE file Symbol
    # (INV-hojus). File-kind is the cross-language canonical for "this file"
    # (see ``analyze.base.make_file_id``); the synthesizer's identity claims
    # (relative path, real end_line) are matched here (INV-vaguj). This
    # Symbol provides an enclosing scope for module-level edges so
    # script-only files remain reachable in slice traversal.
    # The file-kind node carries the module's one-line docstring summary
    # (WI-kazob). py.py is the only producer that can read a Python module
    # docstring — the orchestrator
    # file-symbol synthesizer is language-agnostic — so the file node is
    # emitted whenever the module has executable code OR a docstring. Per
    # the INV-hojus dedup above, this condition only decides WHICH producer
    # emits the single file node (py.py vs the synthesizer); it never
    # doubles it.
    _module_docstring = ast.get_docstring(tree)
    _module_docstring_line = (
        _module_docstring.split("\n")[0].strip()[:80] if _module_docstring else None
    )
    if _has_module_level_code(tree) or _module_docstring:
        end_line = _get_file_end_line(source)
        module_span = Span(
            start_line=1,
            end_line=end_line,
            start_col=0,
            end_col=0,
        )

        # Detect structural entry point: if __name__ == "__main__"
        # This concept enables entrypoint detection for executable Python scripts
        # main_guard indicates "if __name__ == '__main__':" pattern
        module_meta: dict[str, object] | None = None
        if _has_main_guard(tree):
            module_meta = {"concepts": [{"concept": "main_guard", "framework": "python"}]}

        # Match the orchestrator synthesizer's convention: name=path (the
        # repo-relative path when possible). The orchestrator's
        # cli-level path normalize pass strips repo_root from ``.path``
        # but not ``.name``, so the analyzer is responsible for emitting
        # ``name`` already normalized (mirror of INV-vaguj for the
        # analyzer-side producer). Reuses ``file_relative_path`` computed
        # above for the containing identity.
        file_name = file_relative_path

        module_symbol = Symbol(
            id=_make_file_id(str(py_file)),
            name=file_name,
            kind="file",
            language="python",
            path=str(py_file),
            span=module_span,
            origin="",
            origin_run_id="",
            docstring=_module_docstring_line,
            meta=module_meta,
        )
        symbols.append(module_symbol)
        symbol_by_name["<module>"] = module_symbol

    # Emit Symbols for module-level NAME = ... so that `from <mod> import
    # NAME` resolves cross-file rather than externalising (WI-gafog).
    for cs in _emit_module_level_assign_symbols(tree, py_file, module_all):
        symbols.append(cs)
        symbol_by_name[cs.name] = cs

    # Track functions already processed as methods (to avoid duplicates)
    # Key: (start_line, name) tuple
    processed_functions: set[tuple[int, str]] = set()

    # INV-mofav: build a parent map so each FunctionDef can find its
    # immediate enclosing FunctionDef (if any), and emit a qualified
    # name like `outer.inner` or `outermost.middle.inner`.
    parent_map: dict[int, ast.AST] = {}
    for _p in walk_module(tree):
        for _c in ast.iter_child_nodes(_p):
            parent_map[id(_c)] = _p
    func_symbol_by_node_id: dict[int, Symbol] = {}
    # WI-supat: authoritative method Symbol.id -> enclosing class Symbol.id,
    # populated at method creation where both symbols are lexically in hand.
    method_to_enclosing_class_id: dict[str, str] = {}
    # WI-kutal: class Symbol.id -> {short name -> Symbol} for the ``def`` and
    # ``class`` statements of the class's OWN body (methods and nested
    # classes). ``self.x()`` is answered from here (via the class ``self``
    # denotes), never from symbol_by_name. ``class_symbol_by_node_id`` finds a
    # nested class's enclosing class by POSITION (its parent AST node).
    methods_by_class_id: dict[str, dict[str, Symbol]] = {}
    class_symbol_by_node_id: dict[int, Symbol] = {}
    # ``(id of the enclosing FunctionDef node, class name, class Symbol)`` for
    # every class whose nearest enclosing scope is a function: the bindings
    # that function's frame adds for a bare name (``local_classes_by_func_id``).
    local_class_defs: list[tuple[int, str, Symbol]] = []

    def _nearest_scope_node(
        node: ast.AST,
    ) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
        """The function or class whose body directly holds ``node`` (through
        any ``if`` / ``try`` / ``with``), or ``None`` at module level."""
        current = parent_map.get(id(node))
        while current is not None:
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                return current
            current = parent_map.get(id(current))
        return None

    def _enclosing_function_chain(node: ast.AST) -> list[str]:
        """Return the names of enclosing FunctionDef ancestors, outermost-first.

        Stops at the first non-function parent boundary in either direction:
        class bodies and module level don't extend the chain. Used for
        qualified naming of nested functions per INV-mofav. Class methods
        keep their existing `ClassName.method` naming (computed elsewhere).
        """
        chain: list[str] = []
        current = parent_map.get(id(node))
        while current is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                chain.append(current.name)
            current = parent_map.get(id(current))
        chain.reverse()  # outermost first
        return chain

    def _enclosing_scope_chain(node: ast.AST) -> list[str]:
        """Return ALL enclosing Class/Function ancestor names, outermost-first.

        The stable_id v6 scope chain (ADR-0035 §1): unlike
        ``_enclosing_function_chain`` (functions only — used for nested-function display
        naming, INV-mofav), this also folds enclosing CLASSES, so a class/function defined
        inside a *method* of two different classes (``A.t.Mock`` vs ``B.t.Mock``) gets distinct
        ids. Function-only chains collapse those (they see only ``t``); see WI-gitun.
        """
        chain: list[str] = []
        current = parent_map.get(id(node))
        while current is not None:
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                chain.append(current.name)
            current = parent_map.get(id(current))
        chain.reverse()  # outermost first
        return chain

    # Scan for APIRouter prefix assignments (for route path composition)
    router_prefixes = _scan_router_prefixes(tree, repo_root, py_file)
    # What made each module-level name a decorator is a method of
    # (``meta["decorator_receivers"]``).
    receiver_makers = _scan_receiver_makers(tree)

    for node in walk_module(tree):
        if isinstance(node, ast.ClassDef):
            class_name = node.name
            end_line = node.end_lineno or node.lineno
            end_col = node.end_col_offset or 0
            span = Span(
                start_line=node.lineno,
                end_line=end_line,
                start_col=node.col_offset,
                end_col=end_col,
            )

            # Build rich metadata for class (ADR-3aaa)
            class_meta: dict[str, object] = {}

            # Extract decorators with arguments
            if node.decorator_list:
                class_meta["decorators"] = [
                    _extract_decorator_info(dec) for dec in node.decorator_list
                ]

            # Extract base classes
            _bases = _base_class_names(node.bases)
            if _bases:
                class_meta["base_classes"] = _bases

            _ds = ast.get_docstring(node)
            _ds_line = _ds.split("\n")[0].strip()[:80] if _ds else None
            # WI-gipag: decide is_exported for top-level class symbols via
            # the module's __all__ (if present) or the leading-underscore
            # convention. Only top-level classes are candidates for public
            # API here — nested classes defined inside functions are not
            # externally reachable regardless of naming.
            class_is_exported = (
                node.col_offset == 0
                and _is_python_top_level_exported(node.name, module_all)
            )
            # stable_id v6 (ADR-0035 §1, WI-gitun): fold the FULL enclosing scope chain
            # (enclosing classes + functions) into the IDENTITY only, so two same-named classes
            # in distinct scopes (e.g. function-local ``class Args`` in distinct functions, or a
            # ``class Mock`` inside methods of distinct classes) do not collapse. The
            # ``qualified_name`` FIELD carries the same chain (``A.B``, ``outer.Local``):
            # the in-module qualname, as a nested function (``outer.inner``) and a class
            # attribute (``A.B.x``) already do. No module path: that is ADR-0051's axis.
            # ``name`` stays the bare class name.
            class_scoped_name = ".".join(_enclosing_scope_chain(node) + [node.name])
            symbol = Symbol(
                id=_make_symbol_id(str(py_file), node.lineno, end_line, node.name, "class"),
                name=node.name,
                qualified_name=class_scoped_name,
                kind="class",
                language="python",
                path=str(py_file),
                span=span,
                # WI-finam: the IDENTITY chain labels each enclosing ``def``
                # by its signature and decorators (python_scope_labels); the
                # field keeps the in-module names.
                stable_id=_compute_stable_id(
                    node, containing_stable_id=file_containing_id,
                    name=node.name,
                    qualified_name=".".join(
                        python_scope_labels(node, parent_map, arms=True) + [node.name]),
                ),
                shape_id=_compute_shape_id(node, "class"),
                cyclomatic_complexity=_compute_cyclomatic_complexity(node),
                line_span=_compute_line_span(node),
                meta=class_meta if class_meta else None,
                docstring=_ds_line,
                modifiers=_python_visibility_modifiers(node.name),
                is_exported=class_is_exported,
            )
            symbols.append(symbol)
            # Registered under its FULL chain (``A.B``, ``outer.Local``), so a
            # bare key is always a module-level binding: Python reaches a
            # nested class only through its owner and a function-local class
            # only inside that function (:func:`_class_key`).
            symbol_by_name[class_scoped_name] = symbol
            _class_scope = _nearest_scope_node(node)
            if isinstance(_class_scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local_class_defs.append((id(_class_scope), node.name, symbol))
            # WI-kutal: a class nested directly in a class body is that body's
            # attribute, so ``self.<Nested>()`` reaches it.
            class_symbol_by_node_id[id(node)] = symbol
            _parent_class = class_symbol_by_node_id.get(
                id(parent_map.get(id(node)))
            )
            if _parent_class is not None:
                _put_class_body_def(
                    methods_by_class_id.setdefault(_parent_class.id, {}),
                    node.name, symbol,
                )

            # WI-jusus: emit kind="field" Symbols for CLASS
            # ATTRIBUTES — class-body Assign / AnnAssign with Name targets (incl.
            # dataclass fields `x: int` and bare annotations). Instance
            # attributes (`self.x = ...` inside methods) are NOT class-body
            # statements and are out of scope. Identity is class-scoped via the
            # class's file-anchored stable_id (the assemble_stable_id container
            # slot), so same-named fields in different classes/files are distinct.
            for member in node.body:
                attr_names: list[str] = []
                attr_annotation: "ast.expr | None" = None
                if isinstance(member, ast.Assign):
                    for t in member.targets:
                        if isinstance(t, ast.Name):
                            attr_names.append(t.id)
                elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
                    attr_names.append(member.target.id)
                    attr_annotation = member.annotation
                else:
                    continue
                attr_start = member.lineno
                attr_end = member.end_lineno or attr_start
                attr_sig = (
                    _display_annotation(attr_annotation)
                    if attr_annotation is not None else None
                )
                for attr in attr_names:
                    attr_full = f"{class_name}.{attr}"
                    attr_qualified = f"{class_scoped_name}.{attr}"
                    field_sym = Symbol(
                        id=_make_symbol_id(str(py_file), attr_start, attr_end, attr_full, "field"),
                        name=attr_full,
                        kind="field",
                        language="python",
                        path=str(py_file),
                        span=Span(
                            start_line=attr_start,
                            end_line=attr_end,
                            start_col=member.col_offset,
                            end_col=member.end_col_offset or 0,
                        ),
                        origin="",
                        origin_run_id="",
                        shape_id=_compute_value_shape_id(member, "field"),
                        stable_id=assemble_stable_id(
                            "field", 0, "", "",
                            symbol.stable_id or "", attr, attr_qualified, 0,
                        ),
                        signature=attr_sig,
                        modifiers=_python_visibility_modifiers(attr),
                        is_exported=not attr.startswith("_"),
                        qualified_name=attr_qualified,
                    )
                    symbols.append(field_sym)
                    symbol_by_name[attr_qualified] = field_sym

            # Extract methods inside the class: every ``def`` of the class
            # body's own scope, through any ``if`` / ``try`` / ``with`` /
            # loop / ``match`` (WI-sinoz-mafid).
            for item in _class_body_defs(node):
                method_end_line = item.end_lineno or item.lineno
                method_end_col = item.end_col_offset or 0
                method_span = Span(
                    start_line=item.lineno,
                    end_line=method_end_line,
                    start_col=item.col_offset,
                    end_col=method_end_col,
                )
                method_name = f"{class_name}.{item.name}"

                # HTTP-verb-named methods of class-based views (get/post/...)
                # flow through the SAME file-anchored identity path as every
                # other method — make_typed_stable_id / _compute_stable_id with
                # containing_stable_id=symbol.stable_id (the file-anchored
                # parent class). A LOGICAL route id (make_route_stable_id(verb,
                # class_scoped_name)) omits the file, so two same-named
                # top-level CBVs' same verb method would collide cross-file
                # (WI-bolup, INV-tazaj). The route/endpoint signal lives on the
                # SEPARATE route-marker nodes (below), never on the method's
                # own identity.
                # The method's qualified name threads through
                # name/qualified_name so two same-signature test methods in
                # one class don't collide (INV-bazij). The hash takes the
                # NEAREST-class form (``B.go``); the enclosing chain is
                # already in it through the class's own id. The Symbol's
                # ``qualified_name`` field carries the whole chain
                # (``A.B.go``) and is not a hash input.
                stable_id = python_method_stable_id(
                    item, node, symbol.stable_id or "", parent_map,
                )

                # Build rich metadata for method (ADR-3aaa)
                method_meta: dict[str, object] = {}

                # WI-sorop: a method carries its class's bases, the same
                # list the class symbol holds (java/objc pass-1.5 shape),
                # so a ``method_name`` + ``parent_base_class`` framework
                # rule can fire on Python (flask-restful's ``get`` on a
                # ``Resource``, Graphene's ``resolve_*`` on an
                # ``ObjectType``). A method of a baseless class carries
                # no key, as in java.
                _class_bases = class_meta.get("base_classes")
                if isinstance(_class_bases, list):
                    method_meta["parent_base_classes"] = list(_class_bases)

                # Extract decorators with arguments
                if item.decorator_list:
                    method_decorators = [
                        _extract_decorator_info(dec) for dec in item.decorator_list
                    ]
                    method_meta["decorators"] = method_decorators
                    method_receivers = _decorator_receivers(
                        item.decorator_list, receiver_makers,
                    )
                    if method_receivers is not None:
                        method_meta["decorator_receivers"] = method_receivers
                    # Check if any decorator references a prefixed APIRouter
                    if router_prefixes:
                        # iterate the typed local, not the object-typed
                        # method_meta["decorators"] lookup
                        for dec_info in method_decorators:
                            name_val = dec_info.get("name", "")
                            dec_name = name_val if isinstance(name_val, str) else ""
                            dot_idx = dec_name.find(".")
                            if dot_idx > 0:
                                receiver = dec_name[:dot_idx]
                                if receiver in router_prefixes:
                                    method_meta["router_prefix"] = router_prefixes[receiver]
                                    break

                # Extract structured parameters (excluding self/cls)
                params = _extract_parameters_info(item.args, exclude_self=True)
                if params:
                    method_meta["parameters"] = params

                # ADR-0058 / WI-ribak: the DECLARED return type goes to its
                # home here, where the annotation is already in the AST.
                # Verbatim -- ``Optional[Foo]`` included; narrowing is the
                # consumer's policy (_declared_return_type_name), not the
                # producer's.
                if item.returns is not None:
                    method_meta["return_type"] = ast.unparse(item.returns)

                _mds = ast.get_docstring(item)
                _mds_line = _mds.split("\n")[0].strip()[:80] if _mds else None
                _method_modifiers = _python_visibility_modifiers(method_name)
                method_symbol = Symbol(
                    id=_make_symbol_id(str(py_file), item.lineno, method_end_line, method_name, "method"),
                    name=method_name,
                    qualified_name=f"{class_scoped_name}.{item.name}",
                    kind="method",
                    language="python",
                    path=str(py_file),
                    span=method_span,
                    stable_id=stable_id,
                    shape_id=_compute_shape_id(item, "method"),
                    cyclomatic_complexity=_compute_cyclomatic_complexity(item),
                    line_span=_compute_line_span(item),
                    signature=_format_function_signature(
                        item, max_len=_DISPLAY_SIGNATURE_MAX_LEN, render_defaults=True
                    ),
                    docstring=_mds_line,
                    meta=method_meta if method_meta else None,
                    modifiers=_method_modifiers,
                    # Methods get an explicit is_exported like every other
                    # symbol kind here, so none is left ``null`` in the
                    # tri-state field (WI-kohah, INV-kubup).
                    #
                    # THE RULE IS CONJUNCTIVE because reachability is: a
                    # public method of an exported class is reachable from
                    # outside the package, a public method of a PRIVATE
                    # class is not. ``__all__`` never lists methods, so the
                    # CLASS's membership is the authority here and
                    # ``class_is_exported`` (computed above in this same
                    # pass) is the left conjunct.
                    #
                    # The right conjunct reuses ``_method_modifiers`` — the
                    # very list this symbol's ``modifiers`` field carries —
                    # rather than re-deriving the leading-underscore
                    # convention, so the two facts cannot disagree. Dunders
                    # are deliberately NOT private there: ``__init__`` of an
                    # exported class is reachable by constructing it.
                    is_exported=(
                        class_is_exported and not _method_modifiers
                    ),
                )
                symbols.append(method_symbol)
                # Keyed by the class's chain plus the method name
                # (``Class.method``, ``A.B.go``), never the bare name
                # (WI-barip). A bare-name call ``open(...)`` reads
                # this table (Case 1), and Python scoping cannot reach a
                # method from a function body -- a class body is not an
                # enclosing scope -- so a bare key would bind builtins and
                # module functions to same-named methods and overwrite a
                # same-named module function outright. ``self.method()`` reads
                # ``methods_by_class_id`` (WI-kutal); member lookups read
                # this key (:func:`_class_member`).
                symbol_by_name[f"{class_scoped_name}.{item.name}"] = method_symbol
                # Also register the method under its AST node id
                # (collision-immune, mirroring the FunctionDef path below;
                # WI-jafat). Caller resolution in _extract_edges (the
                # `func_symbol_by_node_id.get(id(node))` lookup) reads this,
                # so same-short-name sibling methods (to_dict, __init__, ...)
                # each own their own call lines instead of each other's.
                func_symbol_by_node_id[id(item)] = method_symbol
                # WI-supat: record the AUTHORITATIVE method->enclosing
                # class link. ``symbol`` is the ClassDef's own class Symbol
                # (this loop iterates that class's body), so this is exact for
                # nested / same-short-name classes where a bare-name
                # symbol_by_name lookup would clobber.
                method_to_enclosing_class_id[method_symbol.id] = symbol.id
                # WI-kutal: the class's own body table.
                _put_class_body_def(
                    methods_by_class_id.setdefault(symbol.id, {}),
                    item.name, method_symbol,
                )
                # Track as processed to avoid duplicate extraction
                processed_functions.add((item.lineno, item.name))

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Skip if already processed as a class method
            if (node.lineno, node.name) in processed_functions:
                continue

            # INV-mofav: every FunctionDef / AsyncFunctionDef is emitted as a
            # Symbol, at any nesting depth. A top-level function is named
            # `node.name`; a nested one, decorated or not, takes the qualified
            # name `outer.inner` (recursively `outermost.middle.inner`) to
            # disambiguate same-named nested functions in different parents.
            is_top_level = node.col_offset == 0
            func_chain = _enclosing_function_chain(node)
            is_nested = bool(func_chain)
            if is_nested:
                qualified_name = ".".join(func_chain + [node.name])
                immediate_parent_name = func_chain[-1]
            else:
                qualified_name = node.name
                immediate_parent_name = None
            # stable_id v6 (ADR-0035 §1, WI-gitun): identity uses the FULL enclosing scope
            # chain (classes + functions) so a function nested in a method of distinct classes
            # (``A.t.helper`` vs ``B.t.helper``) gets distinct ids; the function-only
            # ``qualified_name`` above is left untouched (display/lookup, not identity).
            # WI-finam: each enclosing ``def`` is labelled by its signature and
            # decorators, so the locals of a getter and its setter differ.
            scoped_id_name = ".".join(python_scope_labels(node, parent_map) + [node.name])
            # The identity chain also has the branch arms (decision C1).
            identity_name = ".".join(
                python_scope_labels(node, parent_map, arms=True) + [node.name])

            if True:
                # Track as processed
                processed_functions.add((node.lineno, node.name))
                end_line = node.end_lineno or node.lineno
                end_col = node.end_col_offset or 0
                span = Span(
                    start_line=node.lineno,
                    end_line=end_line,
                    start_col=node.col_offset,
                    end_col=end_col,
                )

                # Build rich metadata for function (ADR-3aaa)
                # (route detection happens in the FRAMEWORK_PATTERNS phase, not here)
                func_meta: dict[str, object] = {}

                # Extract decorators with arguments
                if node.decorator_list:
                    func_decorators = [
                        _extract_decorator_info(dec) for dec in node.decorator_list
                    ]
                    func_meta["decorators"] = func_decorators
                    func_receivers = _decorator_receivers(
                        node.decorator_list, receiver_makers,
                    )
                    if func_receivers is not None:
                        func_meta["decorator_receivers"] = func_receivers
                    # Check if any decorator references a prefixed APIRouter
                    if router_prefixes:
                        # iterate the typed local, not the object-typed
                        # func_meta["decorators"] lookup
                        for dec_info in func_decorators:
                            name_val = dec_info.get("name", "")
                            dec_name = name_val if isinstance(name_val, str) else ""
                            dot_idx = dec_name.find(".")
                            if dot_idx > 0:
                                receiver = dec_name[:dot_idx]
                                if receiver in router_prefixes:
                                    func_meta["router_prefix"] = router_prefixes[receiver]
                                    break

                # Extract structured parameters
                params = _extract_parameters_info(node.args, exclude_self=False)
                if params:
                    func_meta["parameters"] = params

                # ADR-0058 / WI-ribak: see the method emit site above.
                if node.returns is not None:
                    func_meta["return_type"] = ast.unparse(node.returns)

                # INV-zudob: the file identity is the containing scope of a
                # top-level function, so two same-signature functions in
                # different modules get distinct stable_ids; INV-bazij: the
                # scope-chain name splits same-named nested functions.
                func_modifiers = _python_visibility_modifiers(node.name)
                func_stable_id = python_callable_stable_id(
                    node, "function", file_containing_id, func_modifiers,
                    name=node.name, qualified_name=identity_name,
                )

                _fds = ast.get_docstring(node)
                _fds_line = _fds.split("\n")[0].strip()[:80] if _fds else None
                # WI-gipag: only top-level functions are candidates for
                # the public API. Nested functions captured here (whether
                # decorated or undecorated under INV-mofav) are never
                # externally reachable via __all__, so is_exported stays
                # False for them.
                func_is_exported = (
                    is_top_level
                    and _is_python_top_level_exported(node.name, module_all)
                )
                # INV-mofav: nested functions stamp the immediate enclosing
                # function name into meta.nesting_parent so consumers can
                # branch on nesting without parsing the qualified `name`.
                if immediate_parent_name is not None:
                    func_meta["nesting_parent"] = immediate_parent_name
                symbol = Symbol(
                    id=_make_symbol_id(str(py_file), node.lineno, end_line, qualified_name, "function"),
                    name=qualified_name,
                    qualified_name=qualified_name,  # WI-fagab (ADR-0032 sibling field)
                    kind="function",
                    language="python",
                    path=str(py_file),
                    span=span,
                    stable_id=func_stable_id,
                    shape_id=_compute_shape_id(node, "function"),
                    meta=func_meta if func_meta else None,
                    cyclomatic_complexity=_compute_cyclomatic_complexity(node),
                    line_span=_compute_line_span(node),
                    signature=_format_function_signature(
                        node, max_len=_DISPLAY_SIGNATURE_MAX_LEN, render_defaults=True
                    ),
                    docstring=_fds_line,
                    modifiers=func_modifiers,
                    is_exported=func_is_exported,
                )
                symbols.append(symbol)
                # Registered under its full scope chain, like a class: a
                # module-level function under its bare name, a nested one
                # under ``outer.inner``, a ``def`` inside a class body's
                # ``if`` / ``try`` under ``Class.name``. Only the first is
                # reachable by a bare name from module code; a bare-name
                # call inside a function finds a nested helper through the
                # per-parent inner_scope map (INV-mofav), so two parents
                # that each define a helper of one short name stay apart.
                symbol_by_name[scoped_id_name] = symbol
                func_symbol_by_node_id[id(node)] = symbol

    # Extract usage contexts for call-based frameworks.
    # UsageContext records feed into YAML-driven enrichment (concept tagging on
    # handler symbols). Route symbols are derived from the same contexts for the
    # route_handler linker, which needs route-marker symbols to create
    # dispatches_to edges. See "Route Detection Architecture" in this
    # module's docstring.
    usage_contexts: list[UsageContext] = []
    # Collect module-level string constants for route path resolution.
    # Enables constant propagation: path(BASE + "/users/", view) → "/api/v1/users/".
    route_local_constants, route_imports = _collect_module_constants(
        tree, repo_root, py_file,
    )
    # Registrations whose handler this file does not declare, for the
    # import-resolution pass, and the marker minted for each registration.
    deferred_refs: _DeferredRefs = []
    marker_by_ctx_id: dict[int, Symbol] = {}

    def _scopes_at(node: ast.AST) -> list[str]:
        """Registry prefixes of the scopes a bare name at ``node`` reaches
        before the module (:data:`_ScopesAt`)."""
        prefixes: list[str] = []
        scope = _nearest_scope_node(node)
        innermost = True
        while scope is not None:
            # A class body is a scope for its own statements only.
            if innermost or not isinstance(scope, ast.ClassDef):
                prefixes.append(
                    ".".join(_enclosing_scope_chain(scope) + [scope.name])
                )
            innermost = False
            scope = _nearest_scope_node(scope)
        return prefixes

    django_contexts = _extract_django_usage_contexts(
        tree, str(py_file), symbol_by_name,
        local_constants=route_local_constants,
        imports=route_imports,
        repo_root=repo_root,
        scopes_at=_scopes_at,
        deferred=deferred_refs,
    )
    usage_contexts.extend(django_contexts)
    # router_prefixes already computed above (before the symbol extraction loop)
    flask_contexts = _extract_flask_usage_contexts(
        tree, str(py_file), symbol_by_name, router_prefixes,
        local_constants=route_local_constants,
        imports=route_imports,
        repo_root=repo_root,
        scopes_at=_scopes_at,
        deferred=deferred_refs,
    )
    usage_contexts.extend(flask_contexts)
    starlette_contexts = _extract_starlette_usage_contexts(
        tree, str(py_file), symbol_by_name,
        imports=route_imports,
        scopes_at=_scopes_at,
        deferred=deferred_refs,
    )
    usage_contexts.extend(starlette_contexts)
    # Calls that hand a library a local callable, where a usage row names the
    # call at that argument; a call a route extractor above owns is left to it.
    deferred_registrations: _DeferredRegistrations = []
    usage_contexts.extend(_extract_registration_usage_contexts(
        tree, str(py_file), symbol_by_name, _scopes_at,
        frozenset(local for local, _ in _py_import_bindings(tree)),
        deferred_registrations,
    ))

    # Create route symbols from Django usage contexts.
    #
    # WI-lojoh: class-based views (registered via Cls.as_view()) get
    # http_method="ANY" so the post-pass `expand_class_based_view_routes`
    # can introspect the view class's get/post/put/patch/delete/head/options
    # methods and emit one route variant per declared method. When the view
    # class lives outside the analyzed repo (e.g. django.contrib.auth.views),
    # the route stays at "ANY" — better than fabricating a wrong "GET".
    # Function-based views keep "GET" (Django dispatches them for any HTTP
    # verb, but GET is the conventional default for static-analysis output).
    handler_ids = {
        s.id for s in symbols if s.kind in _ROUTE_HANDLER_KINDS
    }
    for ctx in django_contexts:
        route_path = ctx.metadata.get("route_path", "")
        view_name = ctx.metadata.get("view_name")
        is_cbv = bool(ctx.metadata.get("is_class_based_view"))
        http_method = "ANY" if is_cbv else "GET"
        extra: dict[str, object] = {"view_name": view_name}
        if is_cbv:
            extra["is_class_based_view"] = True
        # Minted through the shared chokepoint (WI-zugob): Symbol.name is
        # "{METHOD} {path}", and the view's NAME lives in meta["view_name"].
        # When this file declares the view, the marker also carries its id
        # (``handler_ref``), as the Starlette and flask-restful markers do:
        # the name alone cannot tell ``LoginView`` from ``Outer.LoginView``
        # or from a ``LoginView`` of another app.
        marker = make_route_symbol(
            language="python",
            path=str(py_file),
            span=ctx.span,
            method=http_method,
            route_path=route_path,
            origin=PASS_ID,
            # _extract_file_analysis has no AnalysisRun in scope; py.py backfills
            # origin_run_id for every symbol in analyze()
            # (`symbol.origin_run_id = run.execution_id`).
            origin_run_id="",
            handler_ref=ctx.symbol_ref if ctx.symbol_ref in handler_ids else None,
            extra_meta=extra,
        )
        symbols.append(marker)
        marker_by_ctx_id[id(ctx)] = marker

    # Create route symbols from Starlette Route/WebSocketRoute usage contexts.
    # Starlette routes are constructor calls, not method calls on app/router,
    # so emitting a route marker here mirrors the Django path rather than the
    # YAML-only path used for Flask add_url_rule / FastAPI add_api_route.
    for ctx in starlette_contexts:
        route_path = ctx.metadata.get("route_path", "")
        view_name = ctx.metadata.get("view_name")
        # Each usage_context carries a single http_method string (one ctx per
        # method emitted by the producer, WI-kohav); wrap it in a 1-elem list
        # for the per-method minting below.
        methods = [ctx.metadata.get("http_method") or "GET"]
        receiver = ctx.metadata.get("receiver", "Route")
        for method in methods:
            # ADR-0034: canonical IDs forbid ``:`` in the
            # name segment (the same character is the segment separator).
            # The method-disambiguated route name embeds the method and
            # path via ``" "`` so the canonical 5-segment shape holds.
            marker = make_route_symbol(
                language="python",
                path=str(py_file),
                span=ctx.span,
                method=method,
                route_path=route_path,
                origin=PASS_ID,
                # _extract_file_analysis has no AnalysisRun in scope; py.py backfills
                # origin_run_id for every symbol in analyze()
                # (`symbol.origin_run_id = run.execution_id`).
                origin_run_id="",
                handler_ref=ctx.symbol_ref,
                extra_meta={
                    "view_name": view_name,
                    "framework": "starlette",
                    "route_class": receiver,
                },
            )
            symbols.append(marker)
            marker_by_ctx_id[id(ctx)] = marker

    # Create route symbols from Flask-RESTful add_resource usage contexts.
    # add_resource registers all HTTP methods the Resource class defines,
    # but we don't know which methods at static analysis time, so we use
    # ANY as the method.
    for ctx in flask_contexts:
        if ctx.position != "resource_class":
            continue
        route_path = ctx.metadata.get("route_path", "")
        view_name = ctx.metadata.get("view_name")
        marker = make_route_symbol(
            language="python",
            path=str(py_file),
            span=ctx.span,
            method="ANY",
            route_path=route_path,
            origin=PASS_ID,
            # _extract_file_analysis has no AnalysisRun in scope; py.py backfills
            # origin_run_id for every symbol in analyze()
            # (`symbol.origin_run_id = run.execution_id`).
            origin_run_id="",
            handler_ref=ctx.symbol_ref,
            extra_meta={"view_name": view_name},
        )
        symbols.append(marker)
        marker_by_ctx_id[id(ctx)] = marker

    # Two bindings of one name on one line (``x = 1; x = 2``,
    # ``_, a, _ = t``, a class body's ``y = 1; y = 2``) are two symbols with
    # one location id: the later takes its ``@<column>`` (ADR-0036 Ruling 1).
    # Here, before the id-keyed tables below and the edge pass read an id.
    distinguish_same_line_ids(symbols)

    # Compute module name for import resolution
    if repo_root is not None:
        importing_module = _module_name_from_path(py_file, repo_root, source_roots)
    else:
        importing_module = py_file.stem  # Fallback to just filename
    symbol_imports, module_imports, _own_imports = _extract_scoped_imports(
        tree, importing_module,
    )

    # INV-mofav: build the per-parent inner scope map. For each emitted
    # function Symbol whose AST node has an enclosing FunctionDef ancestor,
    # register it under its short name in the parent function's scope.
    nested_by_parent_id: dict[str, dict[str, Symbol]] = {}
    # enclosing_func_id maps every func/method Symbol.id to its
    # nearest enclosing FUNCTION Symbol.id — the SAME parent_map ancestry walk as
    # nested_by_parent_id, but NOT gated on kind (a method's enclosing function
    # IS a real lexical scope). Computed here so _build_scope_stack can
    # materialize the LEGB frame chain without a second walk.
    enclosing_func_id: dict[str, str] = {}
    for _node_id, _sym in func_symbol_by_node_id.items():
        _parent = parent_map.get(_node_id)
        while _parent is not None:
            if isinstance(_parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _parent_sym = func_symbol_by_node_id.get(id(_parent))
                if _parent_sym is not None:
                    enclosing_func_id[_sym.id] = _parent_sym.id
                    # A method must NOT be registered as a VALUE in any
                    # enclosing function's inner scope — otherwise a method
                    # inside a class inside a function would shadow that
                    # function's own nested helper of the same short name at
                    # callee resolution (WI-jafat). (A method can still be a
                    # PARENT: a function nested inside a method registers, keyed
                    # by the method's id.) So the nested-scope VALUE record is
                    # gated on kind, but the enclosing_func_id CHILD record above
                    # is not.
                    if _sym.kind != "method":
                        short_name = _sym.name.rsplit(".", 1)[-1]
                        nested_by_parent_id.setdefault(_parent_sym.id, {})[short_name] = _sym
                break
            _parent = parent_map.get(id(_parent))

    # Per-function LEGB "L" shadow sets (needs the AST nodes, so
    # a dedicated walk — func_symbol_by_node_id is keyed by node id only).
    local_names_by_func_id: dict[str, frozenset[str]] = {}
    for _fn_node in walk_module(tree):
        if isinstance(_fn_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _fn_sym = func_symbol_by_node_id.get(id(_fn_node))
            if _fn_sym is not None:
                local_names_by_func_id[_fn_sym.id] = _collect_scope_local_names(_fn_node)

    # A class declared in a function body is that function's local binding:
    # a bare name reaches it there and in the functions nested in it, and
    # nowhere else. Later source position wins, as for a class body.
    local_classes_by_func_id: dict[str, dict[str, Symbol]] = {}
    for _fn_node_id, _cls_name, _cls_sym in local_class_defs:
        _owner_fn = func_symbol_by_node_id.get(_fn_node_id)
        if _owner_fn is not None:
            _put_class_body_def(
                local_classes_by_func_id.setdefault(_owner_fn.id, {}),
                _cls_name, _cls_sym,
            )

    return FileAnalysis(
        symbols=symbols,
        symbol_by_name=symbol_by_name,
        imports=symbol_imports,
        module_imports=module_imports,
        tree=tree,
        usage_contexts=usage_contexts,
        source=source,
        nested_by_parent_id=nested_by_parent_id,
        func_symbol_by_node_id=func_symbol_by_node_id,
        class_symbol_by_node_id=class_symbol_by_node_id,
        enclosing_func_id=enclosing_func_id,
        local_names_by_func_id=local_names_by_func_id,
        own_imports_by_func_id={
            func_symbol_by_node_id[node_id].id: tables
            for node_id, tables in _own_imports.items()
            if node_id in func_symbol_by_node_id
        },
        method_to_enclosing_class_id=method_to_enclosing_class_id,
        methods_by_class_id=methods_by_class_id,
        local_classes_by_func_id=local_classes_by_func_id,
        deferred_route_refs=[
            (ctx, parts, marker_by_ctx_id.get(id(ctx)))
            for ctx, parts in deferred_refs
        ],
        deferred_registrations=deferred_registrations,
    )


def _collect_call_func_attr_ids(block_nodes: list[ast.AST]) -> set[int]:
    """Return the ``id()``s of Attribute nodes that are the direct callee of a Call.

    An attribute that is a call's ``func`` (``os.getenv(...)``, ``obj.method()``)
    is handled by the calls pipeline; attribute-READ emitters (``module_attr_ref``
    and the WI-gubar ``@property``-read producer) must skip these so they never
    double-emit a read edge for what is really a call callee.
    """
    ids: set[int] = set()
    for root in block_nodes:
        for sub in ast.walk(root):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                ids.add(id(sub.func))
    return ids


def _collect_attr_carriers(block_nodes: list[ast.AST]) -> dict[int, str]:
    """Map each Attribute node a call USES to that call, as ``<callee>@<line>``.

    A stream-object row (``sys.stderr``) is matched through the
    ``module_attr_ref`` edge wherever the object appears, so in
    ``print(k, file=sys.stderr)`` the stream is a taint sink of its own beside
    ``print`` -- one write, two findings, one of them naming a sink with no
    arguments. Recording the call that CARRIES the stream is what makes the
    record checkable and what lets taint recognise the duplicate
    (``taint._subsume_sink_sites``; INV-hopib). Three positions, each DIRECT: a positional
    argument, a keyword value, and the receiver of a method call
    (``sys.stderr.write`` -- whose own callee attribute is skipped by
    :func:`_collect_call_func_attr_ids`, so its receiver is the node that
    reaches here). Nested shapes (``f(g(sys.stderr))``) are carried by the
    INNERMOST call, since that is the call the object is handed to.
    """
    carriers: dict[int, str] = {}
    for root in block_nodes:
        for sub in ast.walk(root):
            if not isinstance(sub, ast.Call):
                continue
            label = f"{ast.unparse(sub.func)}@{sub.lineno}"
            used = [*sub.args, *(kw.value for kw in sub.keywords)]
            if isinstance(sub.func, ast.Attribute):
                used.append(sub.func.value)
            for node in used:
                if isinstance(node, ast.Attribute):
                    carriers[id(node)] = label
    return carriers


def _build_property_getter_index(
    symbols: list[Symbol],
) -> dict[tuple[str, str], Symbol]:
    """Index ``@property`` getters by ``(path, registry key)``, first-getter-wins.

    The key is the method's full chain (``A.B.val``), the one
    :func:`_resolve_property_getter` asks with, so the getters of two
    same-named classes nested in different owners stay apart.

    Built from the per-file symbols BEFORE the name-keyed registries
    (``symbol_by_name`` / the ``(path, qualified)`` index) collapse a getter and
    its same-qualified-name ``@x.setter`` / ``@x.deleter`` to a single last-write
    entry. That collapse retains the setter/deleter, whose recorded decorator is
    the dotted ``x.setter`` / ``x.deleter``; it fails
    :func:`_resolve_property_getter`'s bare-``property`` gate, masking the getter
    and dropping the read edge for a read-write property. This dedicated index,
    consulted first, recovers the getter (WI-sizut).
    """
    index: dict[tuple[str, str], Symbol] = {}
    for sym in symbols:
        if sym.kind != "method":
            continue
        for dec in (sym.meta or {}).get("decorators", []):
            if isinstance(dec, dict) and dec.get("name") == "property":
                index.setdefault((sym.path, sym.qualified_name or sym.name), sym)
                break
    return index


def _resolve_property_getter(
    class_symbol: Symbol,
    attr_name: str,
    local_symbols: dict[str, Symbol],
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
    property_getter_by_path_name: dict[tuple[str, str], Symbol] | None = None,
) -> Symbol | None:
    """Return the class's ``@property`` getter Symbol for ``attr_name``, else None.

    Resolution mirrors the Case 2c method lookup surfaces: the full pipeline's
    ``(path, qualified)`` cross-file index first, then — for single-file
    ``extract_nodes`` where that index is absent and methods are keyed by SHORT
    name — a short-name hit accepted only when its qualified name matches this
    class (guarding the same-short-name-across-classes collision the
    ``(path, qualified)`` index would otherwise disambiguate). Gates on the
    resolved symbol being a *method* carrying the bare ``@property`` decorator
    (``kind == "method"`` and a ``meta['decorators']`` entry whose ``name`` is
    exactly ``"property"`` — a getter, not a ``@x.setter`` whose recorded name
    is the dotted ``"x.setter"``). A plain data field, a non-property method, or
    a missing member returns None, so only a genuine getter invocation (which IS
    a call) emits a ``calls`` edge.
    """
    qualified_name = f"{_class_key(class_symbol)}.{attr_name}"
    # WI-sizut: the dedicated getter index (built pre-collapse) is authoritative
    # — it survives a same-qualified-name @x.setter/@x.deleter that would
    # otherwise mask the getter out of the name-keyed indexes below.
    if property_getter_by_path_name is not None:
        pg = property_getter_by_path_name.get((class_symbol.path, qualified_name))
        if pg is not None:
            return pg
    getter: Symbol | None = None
    if sym_by_path_name is not None:
        getter = sym_by_path_name.get((class_symbol.path, qualified_name))
    if getter is None:
        # Methods are keyed by qualified name in ``local_symbols`` (WI-barip).
        getter = local_symbols.get(qualified_name)
    if getter is None or getter.kind != "method":
        return None
    for dec in (getter.meta or {}).get("decorators", []):
        if isinstance(dec, dict) and dec.get("name") == "property":
            return getter
    return None


# ---------------------------------------------------------------------------
# Sub-scope binding analysis (INV-ruluv).
#
# ``process_code_block`` recurses into comprehension / lambda / nested-def
# bodies. Those are NEW binding scopes: a comprehension for-target, a lambda
# parameter, or a nested-def parameter that SHADOWS an outer ``var_types``-typed
# name must NOT inherit the stale outer type — otherwise the producer emits a
# confidently-wrong ``receiver_type_hint`` (a resolved edge to the wrong
# method/getter). These helpers compute the shadow set to prune before
# descending into a sub-scope. Pruning is applied at scope ENTRY (per node),
# not at the child-descent site, so a NESTED comprehension's inner target is
# pruned too (the inner comp reaches the recursion as a block node, not a
# child).
# ---------------------------------------------------------------------------


def _arg_names(args: ast.arguments) -> set[str]:
    """Every parameter name bound by an ``ast.arguments`` (all kinds)."""
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _collect_target_names(target: ast.expr, out: set[str]) -> None:
    """Gather names bound by a comprehension/assignment target, recursing
    through tuple/list/starred unpacking (``for (a, *rest, (b, c)) in ...``).
    ``Attribute``/``Subscript`` targets bind no new name."""
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, out)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_target_names(elt, out)


def _subscope_bound_names(node: ast.AST) -> set[str]:
    """Names bound in ``node``'s OWN nested scope — the shadow set to prune.

    * Lambda: every parameter name.
    * Comprehension / genexp: every generator for-target name (recursively
      unpacked). Deliberately EXCLUDES walrus (``:=`` / ``ast.NamedExpr``)
      targets — PEP 572 binds those in the ENCLOSING scope, so they keep their
      outer type — and the ``if`` guards / iterables (read positions).
    """
    if isinstance(node, ast.Lambda):
        return _arg_names(node.args)
    if isinstance(node, (ast.ListComp, ast.SetComp,
                         ast.GeneratorExp, ast.DictComp)):
        names: set[str] = set()
        for gen in node.generators:
            _collect_target_names(gen.target, names)
        return names
    return set()  # pragma: no cover - callers gate on comp/lambda nodes


def _comprehension_scope_nodes(node: ast.AST) -> list[ast.AST]:
    """The direct child expressions of a comprehension evaluated in the
    COMPREHENSION's own scope — everything except ``generators[0].iter``, which
    is eagerly evaluated in the ENCLOSING scope before the comp scope exists."""
    if isinstance(node, ast.DictComp):
        parts: list[ast.AST] = [node.key, node.value]
    else:
        parts = [node.elt]  # type: ignore[attr-defined]
    for i, gen in enumerate(node.generators):  # type: ignore[attr-defined]
        parts.append(gen.target)
        if i != 0:  # generators[0].iter is enclosing-scope
            parts.append(gen.iter)
        parts.extend(gen.ifs)
    return parts


#: WI-himim: the medium a stream FACTORY's streams carry, by the factory's
#: import-resolved name, as ``io_target_kind`` (io_boundary's
#: ``_READ_TARGET_KIND_BOUNDARY``: a ``net_stream`` reads as ``net_recv``, a
#: ``pipe`` as ``ipc_recv``). ``StreamReader`` is ONE class fed by a TCP socket,
#: an AF_UNIX socket or a child's pipe; only the call that made it knows which
#: (WI-foloh), so the binding records it and every call through the receiver
#: carries it. go.py stamps a Unix socket ``pipe`` too (WI-kalol). The name
#: carries neither ``KIND`` nor ``BOUNDAR`` on purpose: the axis-drift scanners
#: select dict literals by those name fragments and would read these factory
#: names and media as off-axis ``Symbol.kind`` values (io_boundary.py's maps
#: avoid them for the same reason).
_STREAM_FACTORY_MEDIA: dict[str, str] = {
    "asyncio.open_connection": "net_stream",
    "asyncio.open_unix_connection": "pipe",
    "asyncio.create_subprocess_exec": "pipe",
    "asyncio.create_subprocess_shell": "pipe",
}

#: The ``external_var_types`` key segment under which a receiver's medium is
#: kept: ``reader.\x00io_target_kind``. A dotted key rooted at the receiver, so
#: ``_prune_shadowed`` and ``_bind_project_class_fields`` drop it exactly when
#: they drop the receiver's own type, and a ``\x00`` segment is no Python
#: attribute, so no receiver-type lookup can read it as a field type.
_MEDIUM_SEGMENT = "\x00io_target_kind"


def _assigned_simple_names(targets: "list[ast.expr]") -> list[str]:
    """The plain names an assignment's targets bind: ``a``, ``a, (b, *c)``.

    Attribute and subscript targets bind no name of their own.
    """
    names: list[str] = []
    stack: list[ast.expr] = list(targets)
    while stack:
        target = stack.pop()
        if isinstance(target, ast.Name):
            names.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            stack.extend(target.elts)
        elif isinstance(target, ast.Starred):
            stack.append(target.value)
    return names


def _medium_key(receiver: str) -> str:
    """The ``external_var_types`` key holding ``receiver``'s medium (WI-himim)."""
    return f"{receiver}.{_MEDIUM_SEGMENT}"


def _call_qualified_name(
    call: ast.Call,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    shadowed: frozenset[str],
) -> str | None:
    """The import-resolved qualified name ``call`` calls, or None (WI-himim).

    The name half of :func:`_external_constructor_type`, without its type
    policies: ``asyncio.open_connection(...)`` under ``import asyncio`` and
    ``open_connection(...)`` under ``from asyncio import open_connection`` are
    both ``asyncio.open_connection``. A root the call site's scope shadows, or
    one no import binds, names nothing.
    """
    func = call.func
    if isinstance(func, ast.Name):
        return None if func.id in shadowed else _import_binding_for(
            func.id, imports, module_imports,
        )
    if isinstance(func, ast.Attribute):
        chain = _unwind_attribute_chain(func)
        if chain is None or chain[0].id in shadowed:
            return None
        root, attrs = chain
        if root.id in module_imports:
            return ".".join([module_imports[root.id], *attrs])
        if root.id in imports:
            module, original = imports[root.id]
            return ".".join([module, original, *attrs] if module else [original, *attrs])
    return None


def _prune_shadowed(
    var_types: dict[str, "Symbol"],
    external_var_types: dict[str, str],
    shadow: set[str],
) -> tuple[dict[str, "Symbol"], dict[str, str]]:
    """Return ``(var_types, external_var_types)`` copies with ``shadow`` names
    removed (INV-ruluv). Returns the originals unchanged when ``shadow`` is
    empty (e.g. a no-arg lambda) so no-shadow sub-scopes share the dicts."""
    if not shadow:
        return var_types, external_var_types
    # A field path (``svc.conn``, INV-mumov; ``self.conn``, WI-bufud) is bound
    # to its ROOT: a sub-scope that rebinds ``svc`` must lose ``svc.conn`` with
    # it, and one that rebinds only ``conn`` must not.
    return (
        {k: v for k, v in var_types.items() if k.split(".", 1)[0] not in shadow},
        {
            k: v for k, v in external_var_types.items()
            if k.split(".", 1)[0] not in shadow
        },
    )


def _make_param_type_helpers(
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str],
    resolver: "SymbolResolver | None",
    interprocedural_param_types: dict[tuple[str, int], str],
) -> tuple[
    Callable[[ast.FunctionDef | ast.AsyncFunctionDef], dict[str, Symbol]],
    Callable[[ast.expr], str | None],
    Callable[..., dict[str, str]],
]:
    """One file's ``(param_types, annotation_module_hint, external_param_types)``
    resolvers, closed over that file's import bindings.

    Both :func:`_extract_edges` and the repo-wide class-field pre-pass
    (:func:`_collect_class_field_maps`, run from :func:`analyze_python` before
    any file's edges; INV-mumov) need the same three resolvers for every file,
    so the closures are built here, with the file's bindings as parameters.
    """
    def _extract_param_types(
        func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> dict[str, Symbol]:
        """Extract type information from function parameter annotations.

        Handles simple annotations like:
        - def f(session: Session) -> session maps to Session class
        - def f(item: Item) -> item maps to Item class

        Does not currently handle:
        - Generic types: Optional[T], List[T], etc.
        - String annotations: "Session"
        """
        param_types: dict[str, Symbol] = {}

        for arg in func_node.args.args + func_node.args.kwonlyargs:
            if arg.annotation is None:
                continue

            param_name = arg.arg
            annotation = arg.annotation

            # Handle simple name annotations: param: ClassName
            if isinstance(annotation, ast.Name):
                type_name = annotation.id

                # Check local symbols first
                class_symbol = local_symbols.get(type_name)
                if class_symbol and class_symbol.kind == "class":
                    param_types[param_name] = class_symbol
                    continue

                # Check imports (with suffix matching)
                if type_name in imports:
                    module_name, original_name = imports[type_name]
                    class_symbol = _lookup_symbol_by_module(
                        global_symbols, module_name, original_name, resolver=resolver
                    )
                    if class_symbol and class_symbol.kind == "class":
                        param_types[param_name] = class_symbol

            # Handle attribute annotations: param: module.ClassName
            elif isinstance(annotation, ast.Attribute) and isinstance(
                annotation.value, ast.Name
            ):
                receiver_name = annotation.value.id
                attr_name = annotation.attr
                if receiver_name in module_imports:
                    module_name = module_imports[receiver_name]
                    class_symbol = _lookup_symbol_by_module(
                        global_symbols, module_name, attr_name, resolver=resolver
                    )
                    if class_symbol and class_symbol.kind == "class":
                        param_types[param_name] = class_symbol

        return param_types

    def _annotation_module_hint(annotation: ast.expr) -> str | None:
        """WI-zilag: the external module a parameter annotation names, or ``None``.

        The counterpart to :func:`_extract_param_types`, which resolves annotations to
        IN-REPO class symbols. This one answers the same question for types the repo does
        not define, so an annotated receiver reaches the I/O catalogue.

        BINDING-CHECKED, and that is the whole design rather than a precaution. A minted
        module hint is trusted downstream — it bypasses both ``gate_named_entry`` and the
        ``ambiguous_names`` net by design (gating the hinted path would drop most
        reported boundaries for no precision gain), so a wrong hint is a
        confident false boundary AND a false taint sink, never silence.

        Emitting the RAW annotation text instead produces false boundaries: ``conn:
        Connection`` would match ``sqlite3.Connection.execute`` and mint a
        database-zone taint sink, because ``_module_matches`` accepts an unqualified
        reference as a component suffix. Resolved through its import binding the same
        annotation yields ``sqlalchemy.engine.Connection``, which does not match.

        * ``ast.Name`` (``p: Path``) → whatever an import binds that name to, via
          :func:`_import_binding_for` — the same predicate INV-kipor's constructor gate
          uses. An unbound name is a builtin or a first-party class and returns ``None``.
        * ``ast.Attribute`` (``p: pathlib.Path``) → resolved only when the ROOT is a real
          module import, so an alias expands (``import pathlib as pl`` → ``pl.Path``
          becomes ``pathlib.Path``) and an unimported root is refused.
        * Everything else — ``Optional[X]`` / ``X | None`` (no single type), forward-
          reference strings, generics — returns ``None``. They cannot be pinned to one
          module, which is the same line ``taint_refine``'s WI-dozon pinning draws.
        """
        return _binding_checked_type_hint(annotation, imports, module_imports)

    def _extract_external_param_types(
        func_node: ast.FunctionDef | ast.AsyncFunctionDef,
        param_types: dict[str, Symbol],
        owner: Symbol | None = None,
        *,
        position_offset: int = 0,
    ) -> dict[str, str]:
        """WI-zilag: parameters whose annotation names an external catalogued type.

        Scoped to PARAMETERS deliberately: an annotated parameter is the shape that
        carries nearly all annotated receivers that reach the catalogue. Return-annotated
        factories, attribute reads and generics add little or nothing here, so routing
        them would add trust surface for no recall. (An annotated assignment, ``d: Path = raw``, is typed separately in
        the assignment walk, where it can seed a derivation chain.)

        ``param_types`` wins: a parameter already resolved to an in-repo class is
        first-party and carries no catalogue meaning, so an in-file ``class Path`` is not
        overridden by a same-named import.
        """
        external: dict[str, str] = {}
        for arg in func_node.args.args + func_node.args.kwonlyargs:
            if arg.annotation is None or arg.arg in param_types:
                continue
            hint = _annotation_module_hint(arg.annotation)
            if hint is not None:
                external[arg.arg] = hint
        # A receiver that arrives as a BARE parameter names no module, so
        # without this `sock.sendall(x)` emits the `external` placeholder and
        # every consumer refuses it as an untyped method call. The type is not
        # inferable from the body — that is what makes this interprocedural —
        # but the repository's own call sites carry it, and
        # ``interprocedural_param_types`` holds the positions where every
        # observed call site agreed (INV-fibis). THE ANNOTATION WINS: the declaration is
        # better evidence and it is binding-checked, so this only fills
        # parameters the loop above left empty, and never overrides an in-repo
        # class (``param_types``), which is first-party and carries no
        # catalogue meaning.
        # ``position_offset`` is how many of ``func_node``'s leading positional
        # parameters the CALL SITE does not write. It is 0 for a plain function
        # -- argument i is parameter i -- and 1 for an ``__init__`` reached
        # through its class, where ``Client(sock)`` writes one argument and the
        # parameter list is ``(self, sock)``. Subtracting it here, in the one
        # place the index is consumed, is what keeps the hazard from spreading:
        # a minted hint bypasses both ``gate_named_entry`` and the
        # ``ambiguous_names`` net by design, so an off-by-one does not fail
        # loudly -- it types the WRONG parameter, confidently. The negative
        # positions this skips are exactly the unwritten ones (``self``).
        if owner is not None and interprocedural_param_types:
            positional = list(func_node.args.posonlyargs) + list(
                func_node.args.args
            )
            for pos, arg in enumerate(positional):
                if arg.arg in external or arg.arg in param_types:
                    continue
                if arg.annotation is not None:
                    continue
                call_site_pos = pos - position_offset
                if call_site_pos < 0:
                    continue
                hint = interprocedural_param_types.get(
                    (owner.id, call_site_pos),
                )
                if hint is not None:
                    external[arg.arg] = hint
        return external

    return _extract_param_types, _annotation_module_hint, _extract_external_param_types


def _class_name_counts(tree: ast.AST) -> dict[str, int]:
    """Per-file class SHORT-NAME multiplicity (WI-supat), nested included."""
    counts: dict[str, int] = {}
    for _cnode in walk_module(tree):
        if isinstance(_cnode, ast.ClassDef):
            counts[_cnode.name] = counts.get(_cnode.name, 0) + 1
    return counts


def _collect_class_field_maps(
    tree: ast.AST,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str],
    resolver: "SymbolResolver | None",
    class_name_counts: dict[str, int],
    interprocedural_param_types: dict[tuple[str, int], str] | None = None,
    *,
    class_symbol_by_node_id: dict[int, Symbol],
) -> tuple[
    dict[str, dict[str, Symbol]],
    dict[str, frozenset[str]],
    dict[str, dict[str, str]],
]:
    """Per-class ``__init__`` field types for one file, keyed by bare class name:
    ``(field_types, own_field_names, external_field_types)``.

    ``field_types`` is Symbol-valued (an in-repo class), ``external_field_types``
    a module string (``sqlite3.Connection``) for a field the in-repo map cannot
    hold; ``own_field_names`` is EVERY ``self.X`` target. Stamps ``meta["fields"]``
    / ``meta["field_type_ids"]`` on the class symbol as a side effect (WI-hiziz,
    WI-supat), which is idempotent.

    This runs as a repo-wide pre-pass rather than inside :func:`_extract_edges`
    because a caller in ANOTHER file holding an instance (``svc = Service();
    svc.conn.execute``) needs the map of a class that file never defines, and
    running per file at edge time would be order-dependent besides (INV-mumov).
    :func:`analyze_python` calls this once per file up front and re-keys the
    results by class-symbol id, which is also what makes a same-short-name
    class in two files unambiguous.
    """
    _extract_param_types, _annotation_module_hint, _extract_external_param_types = (
        _make_param_type_helpers(
            local_symbols, imports, global_symbols, module_imports, resolver,
            interprocedural_param_types or {},
        )
    )
    class_field_types: dict[str, dict[str, Symbol]] = {}
    # The NAMES of ALL __init__ ``self.X`` targets per class (typed or not;
    # WI-hiziz), so the Site-3 emit can exclude an OWN field the
    # child assigns from a factory / untyped param (``self.f = make_conn()``) —
    # which ``class_field_types`` (typed-only) misses. An own field is never
    # inherited, so excluding it prevents a confidently-wrong Site-3 resolution
    # to a same-named PARENT field of a different type.
    class_own_field_names: dict[str, frozenset[str]] = {}
    #: The EXTERNAL counterpart to ``class_field_types`` (INV-fibis),
    #: mapping class -> field -> catalogued module path. It exists because
    #: ``class_field_types`` is ``Symbol``-valued and therefore, BY CONSTRUCTION,
    #: can only ever hold an in-repo class. Locals have both halves
    #: (``var_types`` / ``external_var_types``, WI-fuvuj); this gives fields the
    #: same, so ``self.sock = socket.socket(); self.sock.sendall(x)`` reaches the
    #: catalogue just as ``s = socket.socket(); s.sendall(x)`` does -- two
    #: spellings of one fact.
    #:
    #: THIS SUPPLIES EVIDENCE; IT DOES NOT WIDEN A MATCHER. The sink/boundary
    #: lookup refuses an untyped method receiver twice over, and both refusals
    #: are deliberate (INV-nuhun, INV-tapat, INV-maluk). Nothing here touches that gate: it hands the gate the module
    #: hint it has always asked for, which is the only sound way past it.
    class_external_field_types: dict[str, dict[str, str]] = {}
    for node in walk_module(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        init_method = None
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__":
                init_method = item
                break
        if init_method is None:
            continue
        init_param_types = _extract_param_types(init_method)
        # INV-dulum: ``__init__``'s own value bindings. ``def __init__(self,
        # socket): self.s = socket.socket()`` must not type the field as the
        # stdlib socket. One frame: the pre-pass has no enclosing chain, so a
        # class nested in a function does not see that function's bindings.
        _init_shadow = _collect_scope_value_names(init_method)
        _init_imports = _scope_live(imports, _init_shadow)
        _init_module_imports = _scope_live(module_imports, _init_shadow)
        # THE OWNER IS THE CLASS, NOT ``__init__``, because that is the symbol
        # a caller names: ``Client(sock)`` resolves to the class, so that is the
        # id the call-site index is keyed on. ``position_offset=1`` is the
        # matching correction -- the argument the caller writes at 0 is the
        # parameter ``__init__`` declares at 1, after ``self``.
        #
        # The class symbol is found by POSITION (``class_symbol_by_node_id``),
        # not by name: a nested class is not registered under its bare name,
        # and a same-named class elsewhere in the file is a different class.
        _init_owner = class_symbol_by_node_id.get(id(node))
        init_external_types = _extract_external_param_types(
            init_method, init_param_types, _init_owner, position_offset=1,
        )
        field_types: dict[str, Symbol] = {}
        external_field_types: dict[str, str] = {}
        own_field_names: set[str] = set()
        for stmt in ast.walk(init_method):
            # Scan both ``self.x = v`` (Assign) and ``self.x: T = v`` /
            # ``self.x: T`` (AnnAssign). Skipping the annotated form would leave
            # an annotated own field out of own_field_names (eligible for a
            # confidently-wrong Site-3 hint to a same-named PARENT field of a
            # different type) and out of field_types (WI-sajub).
            if isinstance(stmt, ast.Assign):
                assign_targets: list[ast.expr] = list(stmt.targets)
                assign_value: ast.expr | None = stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                assign_targets = [stmt.target]
                assign_value = stmt.value  # None for a bare ``self.x: T``
            else:
                continue
            # The declared annotation of ``self.x: T = v``. Read here rather
            # than inside the target loop because AnnAssign has exactly one
            # target, and because the ANNOTATION IS THE BEST EVIDENCE available
            # for the field -- the same precedence WI-zilag gives a parameter's
            # annotation over any inference about it.
            ann_expr = (
                stmt.annotation if isinstance(stmt, ast.AnnAssign) else None
            )
            for target in assign_targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                ):
                    field_name = target.attr
                    own_field_names.add(field_name)
                    # Three shapes carry an external type, in precedence order.
                    # Each mirrors a shape already trusted for a LOCAL, and each
                    # reuses that shape's existing resolver rather than
                    # re-deciding trust here -- ``_annotation_module_hint`` and
                    # ``_external_constructor_type`` both carry the INV-kipor
                    # binding check, so an in-file ``class Path`` is refused for
                    # a field exactly as it is for a local.
                    _ext_hint: str | None = None
                    if ann_expr is not None:
                        _ext_hint = _annotation_module_hint(ann_expr)
                    if _ext_hint is None and isinstance(assign_value, ast.Name):
                        _ext_hint = init_external_types.get(assign_value.id)
                    if _ext_hint is None and isinstance(assign_value, ast.Call):
                        _ext_hint = _external_constructor_type(
                            assign_value, _init_imports, _init_module_imports,
                            shadowed=_init_shadow,
                        )
                    if _ext_hint is not None:
                        external_field_types[field_name] = _ext_hint
                    # self.field = param where param has a type annotation
                    if isinstance(assign_value, ast.Name) and assign_value.id in init_param_types:
                        field_types[field_name] = init_param_types[assign_value.id]
                    # self.field = ClassName()
                    elif isinstance(assign_value, ast.Call):
                        assigned_class = _resolve_call_target(
                            assign_value, local_symbols, _init_imports,
                            global_symbols, _init_module_imports, resolver
                        )
                        if assigned_class and assigned_class.kind == "class":
                            field_types[field_name] = assigned_class
        if own_field_names:
            class_own_field_names[node.name] = frozenset(own_field_names)
        # THE IN-REPO TYPE WINS, applied after the scan rather than during it so
        # a later ``self.x = InRepoClass()`` still beats an earlier external
        # guess about the same field. A first-party class is resolvable to a real
        # symbol and carries no catalogue meaning, so letting an external hint
        # stand beside it would only offer a worse answer to the same question.
        external_field_types = {
            _k: _v for _k, _v in external_field_types.items()
            if _k not in field_types
        }
        if external_field_types:
            class_external_field_types[node.name] = external_field_types
        if field_types:
            class_field_types[node.name] = field_types
            # Site 3 (WI-hiziz), mirroring java.py: attach
            # {field: type_short_name} to the class symbol's meta["fields"] so
            # inherited_calls._walk_parents_for_field can resolve a
            # self.field.method() where ``field`` is declared on a PARENT.
            # The Symbol is the one emitted in the node list (shared
            # reference), found by position, so this mutates it.
            # Only ADDS the "fields" key — a class's existing base_classes /
            # decorators meta survives. ``_ft.name`` is the type's full name,
            # matching the linker's ``class_ids_by_name`` keys.
            _cls_sym = class_symbol_by_node_id.get(id(node))
            if _cls_sym is None:  # pragma: no cover - every ClassDef has a symbol
                continue
            if _cls_sym.meta is None:
                _cls_sym.meta = {}
            _cls_sym.meta["fields"] = {
                _fn: _ft.name for _fn, _ft in field_types.items()
            }
            # WI-supat: parallel {field: type_id} map so
            # inherited_calls Site-3 can disambiguate a same-short-name field
            # TYPE precisely instead of biasing to unresolved. Per-field gated by
            # the SAME trustworthiness check as receiver_type_id (file-unique type
            # name AND not import-shadowed — the field-type inference is the same
            # bare-name local-first resolution); an untrustworthy entry is omitted
            # so the linker keeps the safe field-type name+guard path. Only added
            # when at least one field type is trustworthy (a java or id-less parent
            # with no field_type_ids stays name-only, and the linker's
            # ``.get("field_type_ids") or {}`` tolerates its absence).
            _field_type_ids = {
                _fn: _ft.id for _fn, _ft in field_types.items()
                if _receiver_type_id_trustworthy(
                    _ft, class_name_counts, imports, module_imports,
                    local_symbols,
                )
            }
            if _field_type_ids:
                _cls_sym.meta["field_type_ids"] = _field_type_ids
    return class_field_types, class_own_field_names, class_external_field_types


@dataclass
class DjangoRelationIndex:
    """Project-wide index of Django relation accessors and manager attributes,
    keyed by class-symbol id (WI-gulaz, INV-mumov).

    WHY IT EXISTS. Django's reverse-relation manager is declared on the OTHER
    side of the relation: ``order.payments`` is a manager because
    ``Payment.order = ForeignKey(Order, related_name="payments")`` says so, in
    a file the caller of ``order.payments.create(...)`` need never import. A
    per-file analysis cannot see it: the syntactic marker reaches only the
    literal ``.objects``, so related-name accessors, custom manager names
    (``Checkin.all``) and the RelatedManager's own write surface (``add`` /
    ``remove`` / ``clear`` / ``set``) all need this index to be typed.

    Built ONCE per repository in :func:`analyze_python`'s pre-pass, beside the
    class field maps and for the same reason (a class defined in another file;
    order independence), by :func:`_collect_django_relation_index`. Consulted
    through :class:`_DjangoReceiverOracle`, which adds the per-block context
    (``var_types``, the enclosing class) the index itself does not hold.

    * ``related_managers[C][accessor]`` -- the model whose instances the
      manager on a ``C`` instance yields: a reverse FK accessor
      (``related_name`` or Django's default ``<model>_set``), a reverse M2M
      accessor, or a forward M2M field. A ``OneToOneField`` reverse accessor is
      an INSTANCE, not a manager, and is deliberately absent.
    * ``relation_fields[C][field]`` -- the target model a forward ``ForeignKey``
      / ``OneToOneField`` field on ``C`` holds an instance of, so
      ``self.order.payments`` types through two declared hops.
    * ``manager_names[C]`` -- class-level attributes of a Django MODEL assigned
      from a manager constructor (``all = ScopedManager(...)``,
      ``objects = TeamQuerySet.as_manager()``, ``Manager.from_queryset(QS)()``),
      ``objects`` itself excluded (it stays the syntactic marker).
    * ``project_bases[C]`` -- the resolved in-repo bases, because ownership
      WALKS them: an accessor declared through ``ForeignKey("self",
      related_name="addons")`` on an abstract base is owned by every concrete
      subclass, and a manager declared on an abstract base is inherited.
    * ``class_methods[C]`` -- the methods ``C``'s own body defines, read by
      :meth:`defines_in_bases` so a ``super().save()`` whose next project base
      overrides ``save`` is NOT counted as the write (the write is typed at
      that base's own ``super()`` call, so one logical write is counted once).
    * ``model_ids`` -- the classes verified to be Django models (a
      ``models.Model`` base, a ``django.db.models`` field, or a project base
      that is one), the gate on ``manager_names`` and on the ``.objects``
      instance binding: a non-model class with an attribute called ``all`` or
      ``objects`` is refused.
    * ``property_managers[C][name]`` -- ``(kind, model)`` for a ``@property``
      / ``@cached_property`` getter on a model ``C`` whose single ``return``
      is a manager or a QuerySet (WI-valav): e.g. an ``Order.fees`` that
      returns ``self.all_fees(manager='objects')`` makes ``order.fees`` the
      same related manager ``order.all_fees`` is, though the relation
      declarations alone say nothing about it. Filled by
      :func:`_collect_django_property_managers` after this index is built,
      because adjudicating a return expression needs the finished index.
    * ``property_kinds_by_name[name]`` -- the same population keyed by the
      property NAME alone, for the name-only rule (INV-mumov), filled once at
      the end of that pass.

    THE REFUTATION CONDITION: an accessor-like attribute on a receiver whose
    resolved class does NOT own it must not be typed. That is a property of
    the lookup, not a filter: a serializer field named ``meta_properties``, or
    a known class that declares no such accessor, misses the index and keeps
    the ``external`` slot. A ``@property`` returning a QuerySet IS owned by
    its class, so it is typed -- but only when the getter's RETURN EXPRESSION
    is a manager or a QuerySet under this index, never because of what the
    property is called (WI-valav). A root about which nothing is known may
    still be typed by the accessor NAME, when this project declares it (the
    name-only rule in :class:`_DjangoReceiverOracle`, INV-mumov).
    """

    related_managers: dict[str, dict[str, Symbol]] = field(default_factory=dict)
    relation_fields: dict[str, dict[str, Symbol]] = field(default_factory=dict)
    manager_names: dict[str, set[str]] = field(default_factory=dict)
    project_bases: dict[str, list[Symbol]] = field(default_factory=dict)
    model_ids: set[str] = field(default_factory=set)
    class_by_id: dict[str, Symbol] = field(default_factory=dict)
    class_methods: dict[str, set[str]] = field(default_factory=dict)
    #: Lazily materialised union of every declared accessor name, for
    #: :meth:`declares_accessor_anywhere`. Not an input; derived from
    #: ``related_managers`` on first use.
    _accessor_names: "set[str] | None" = field(default=None, repr=False, compare=False)
    #: WI-zamud: ``instance_field_types[C][field]`` -- the model class that a
    #: field assigned in ``C``'s ``setUp`` / ``setUpTestData`` / ``setUpClass``
    #: holds an instance of. A Django TEST class builds its fixture there, not
    #: in ``__init__``, so ``_collect_class_field_maps`` (which reads
    #: ``__init__`` and nothing else) types none of it, and every chain hanging
    #: off it -- accessor hops and direct instance writes
    #: (``self.order.save()``) alike -- would dead-end at the ``external`` slot.
    #:
    #: SEPARATE FROM ``relation_fields`` ON PURPOSE. That map holds a DECLARED
    #: schema relation -- a ``ForeignKey`` the model class states -- and is
    #: evidence about the repository. This one holds an INFERRED binding from a
    #: fixture method body, which is weaker evidence about one test class. They
    #: are read in that order (declared first, inferred only on a miss) so a
    #: real relation can never be shadowed by a same-named fixture field.
    instance_field_types: dict[str, dict[str, Symbol]] = field(default_factory=dict)
    #: WI-valav: see the class docstring. ``kind`` is the manager-root kind the
    #: oracle answers with -- ``"related"`` (a RelatedManager, which keeps its
    #: ``add`` / ``remove`` / ``clear`` / ``set`` write surface), ``"manager"``
    #: (a model manager such as ``.objects``) or ``"queryset"`` (neither has a
    #: write surface of its own); ``model`` is the class the manager yields, or
    #: ``None`` when the root's class did not resolve.
    property_managers: dict[str, dict[str, "tuple[str, Symbol | None]"]] = field(
        default_factory=dict,
    )
    property_kinds_by_name: dict[str, str] = field(default_factory=dict)

    def property_manager(self, cls: Symbol, name: str) -> "tuple[str, Symbol | None] | None":
        """``(kind, model)`` when ``<cls instance>.<name>`` is a property the
        index admitted. Walks the project bases, so a property declared on an
        abstract base (pretix's ``AbstractPosition``) is owned by every
        concrete subclass, exactly as :meth:`accessor_model` walks them."""
        for owner in self._lineage(cls):
            hit = self.property_managers.get(owner.id, {}).get(name)
            if hit is not None:
                return hit
        return None

    def fixture_field_model(self, cls: Symbol, name: str) -> Symbol | None:
        """The model ``<cls instance>.<name>`` is when a setUp-family method
        bound it. Walks the project bases, which is what makes the INHERITED
        case work -- a test commonly consumes a fixture its base test class
        built, and the lineage walk is the same one
        :meth:`accessor_model` and :meth:`relation_target` already use, so a
        deep test-mixin chain resolves without a second inheritance rule.
        """
        for owner in self._lineage(cls):
            hit = self.instance_field_types.get(owner.id, {}).get(name)
            if hit is not None:
                return hit
        return None

    def __bool__(self) -> bool:
        # ``model_ids`` COUNTS. A Django app whose models declare no relation
        # and no custom manager still needs the lineage for the instance-write
        # rules (WI-gamas); without this clause ``analyze_python`` would pass
        # ``None`` and every one of them would silently not apply.
        return bool(self.related_managers or self.manager_names or self.model_ids)

    def _lineage(self, cls: Symbol) -> Iterator[Symbol]:
        """``cls`` then its project bases, breadth-first, each once."""
        seen: set[str] = set()
        queue = [cls]
        while queue:
            current = queue.pop(0)
            if current.id in seen:
                continue
            seen.add(current.id)
            yield current
            queue.extend(self.project_bases.get(current.id, ()))

    def accessor_model(self, cls: Symbol, name: str) -> Symbol | None:
        """The model ``<cls instance>.<name>`` yields when it is a manager."""
        for owner in self._lineage(cls):
            hit = self.related_managers.get(owner.id, {}).get(name)
            if hit is not None:
                return hit
        return None

    def relation_target(self, cls: Symbol, name: str) -> Symbol | None:
        """The model ``<cls instance>.<name>`` IS when it is a forward FK / O2O field."""
        for owner in self._lineage(cls):
            hit = self.relation_fields.get(owner.id, {}).get(name)
            if hit is not None:
                return hit
        return None

    def declares_accessor_anywhere(self, name: str) -> bool:
        """Does ANY project model declare ``name`` as a relation accessor?

        The class-keyed lookups above answer "does THIS class own it?", which
        needs the root's class. This one drops that requirement deliberately,
        for the single case in :meth:`_DjangoReceiverOracle.manager_root` where
        nothing at all is known about the root: the MODULE slot needs only
        "a Django manager", never which model, so the owner is not required to
        fill it. ``manager_model`` keeps the class-keyed rule, so the instance
        binding is unaffected and no model is stamped from this answer.

        Derived, not stored: ``related_managers`` is built once per repository
        in a pre-pass and never mutated afterwards, and the set is materialised
        on first use. In a non-Django repository it is empty, which is why this
        rule cannot fire there at all.
        """
        cached = self._accessor_names
        if cached is None:
            cached = {
                accessor
                for owned in self.related_managers.values()
                for accessor in owned
            }
            object.__setattr__(self, "_accessor_names", cached)
        return name in cached

    def is_manager_name(self, cls: Symbol, name: str) -> bool:
        return any(
            name in self.manager_names.get(owner.id, ())
            for owner in self._lineage(cls)
        )

    def defines_on_lineage(self, cls: Symbol, name: str) -> bool:
        """True iff ``cls`` itself or a PROJECT BASE of it defines ``name``, so
        ``<instance>.<name>()`` reaches the project's override rather than
        Django's own (WI-kufok)."""
        return name in self.class_methods.get(cls.id, ()) or self.defines_in_bases(cls, name)

    def defines_in_bases(self, cls: Symbol, name: str) -> bool:
        """True iff a PROJECT BASE of ``cls`` -- not ``cls`` itself -- defines
        ``name``, so ``super().<name>()`` inside ``cls`` reaches that base's
        override rather than Django's own (WI-gamas)."""
        return any(
            name in self.class_methods.get(owner.id, ())
            for base in self.project_bases.get(cls.id, ())
            for owner in self._lineage(base)
        )


def _dotted_import_binding(
    expr: ast.expr,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> str | None:
    """The dotted path an expression NAMES through this file's imports.

    ``models.ForeignKey`` under ``from django.db import models`` is
    ``django.db.models.ForeignKey``; ``ForeignKey`` under ``from
    django.db.models import ForeignKey`` is the same string; ``dm.ForeignKey``
    under ``import django.db.models as dm`` too. A chain whose root no import
    binds -- a local class, a builtin, a variable -- returns ``None``, which
    is what keeps an in-repo ``class ForeignKey`` out of the relation index.
    """
    parts: list[str] = []
    node = expr
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    root = _import_binding_for(node.id, imports, module_imports)
    if root is None:
        return None
    return ".".join([root, *reversed(parts)])


def _django_relation_shape(callee: str | None) -> str | None:
    """``"fk"`` / ``"o2o"`` / ``"m2m"`` for a relation-field constructor path
    (the shape of the relation, not a ``Symbol.kind``)."""
    if callee is None:
        return None
    owner, _, leaf = callee.rpartition(".")
    if owner not in DJANGO_RELATION_FIELD_OWNERS:
        return None
    return DJANGO_RELATION_CONSTRUCTORS.get(leaf)


def _is_django_manager_constructor(call: ast.Call, callee: str | None) -> bool:
    """Whether a class-body ``x = <call>`` builds a Django Manager.

    Three spellings, none of them type-checked against Django's source (the
    library is not analysed): the constructor's NAME ends in ``Manager``
    (``models.Manager()``, ``ScopedManager(...)``, a project
    ``VisibleOnlyManager()``), ``<QuerySet>.as_manager()``, or
    ``Manager.from_queryset(<QuerySet>)()``. The rule is admitted because the
    class it applies to is separately verified to be a Django model
    (:attr:`DjangoRelationIndex.model_ids`) and the emission it licenses is
    bounded to the closed ORM method set -- the same two guards the
    ``.objects`` marker has (WI-sozoj).
    """
    func = call.func
    leaf = callee.rpartition(".")[2] if callee else (
        func.id if isinstance(func, ast.Name)
        else func.attr if isinstance(func, ast.Attribute)
        else ""
    )
    if leaf.endswith("Manager"):
        return True
    if isinstance(func, ast.Attribute) and func.attr == "as_manager":
        return True
    return (
        isinstance(func, ast.Call)
        and isinstance(func.func, ast.Attribute)
        and func.func.attr == "from_queryset"
    )


def _make_class_name_resolver(
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    class_name_counts: dict[str, int],
    resolver: "SymbolResolver | None",
) -> Callable[[str], Symbol | None]:
    """The project CLASS a bare name denotes in one file.

    Shared by ``_extract_edges`` and the setUp pre-pass
    (:func:`_collect_django_setup_fields`, WI-zamud), which runs before any
    block walk. A second copy of "which names are class roots" would be a
    second home for one fact -- the two would drift, and the pre-pass's answer
    would silently win wherever it bound a field. One definition, two callers.
    """

    def _resolve(name: str) -> Symbol | None:
        sym = local_symbols.get(name)
        if sym is not None:
            if sym.kind == "class" and class_name_counts.get(name, 0) == 1:
                return sym
            return None
        if name in imports:
            _module, _original = imports[name]
            found = _lookup_symbol_by_module(
                global_symbols, _module, _original, resolver=resolver,
            )
            return found if found is not None and found.kind == "class" else None
        return None

    return _resolve


def _collect_django_relation_index(
    file_analyses: dict[Path, FileAnalysis],
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> DjangoRelationIndex:
    """Build the :class:`DjangoRelationIndex` for a repository.

    One pass over every parsed file's class bodies
    (:func:`_index_django_relations_in_file`), then a fixed point over the
    resolved project bases so a class whose base is a model is a model
    (``Order(LoggedModel)``), and manager names are kept on models only.
    """
    index = DjangoRelationIndex()
    classes_by_short_name: dict[str, dict[str, Symbol]] = {}
    for _fa in file_analyses.values():
        for _sym in _fa.symbols:
            if _sym.kind == "class":
                classes_by_short_name.setdefault(_sym.name, {})[_sym.id] = _sym
    for analysis in file_analyses.values():
        if not isinstance(analysis.tree, ast.Module):  # pragma: no cover - always ast.parse output
            continue
        _index_django_relations_in_file(
            index, analysis.tree, analysis, global_symbols, resolver, classes_by_short_name,
        )
    changed = True
    while changed:
        changed = False
        for cls_id, bases in index.project_bases.items():
            if cls_id not in index.model_ids and any(b.id in index.model_ids for b in bases):
                index.model_ids.add(cls_id)
                changed = True
    index.manager_names = {
        cls_id: names for cls_id, names in index.manager_names.items()
        if cls_id in index.model_ids
    }
    return index


def _is_property_getter_decorator(dec: ast.expr) -> bool:
    """``@property`` or ``@cached_property`` -- an attribute READ that runs the
    getter and yields its return value, which is the only fact WI-valav uses.

    ``functools.cached_property`` and ``django.utils.functional.cached_property``
    are matched by their attribute form too. A ``@x.setter`` / ``@x.deleter``
    is an ``ast.Attribute`` on the property itself and is not a getter, so it
    never matches (the WI-sizut collision cannot arise from the AST).
    """
    if isinstance(dec, ast.Name):
        return dec.id in ("property", "cached_property")
    return isinstance(dec, ast.Attribute) and dec.attr == "cached_property"


def _single_return_value(fn: ast.FunctionDef) -> ast.expr | None:
    """The value of ``fn``'s ONE ``return`` statement, else ``None``.

    Two returns refuse, even if both are managers: a getter that returns a
    QuerySet on one branch and ``None`` on another is not a manager, and
    adjudicating per branch would type the attribute on the branch nobody can
    tell apart at the call site. A nested ``def`` / ``class`` has its own
    returns and is not counted.
    """
    returns: list[ast.Return] = []
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Return):
            returns.append(node)
        stack.extend(ast.iter_child_nodes(node))
    if len(returns) != 1:
        return None
    return returns[0].value


def _django_manager_expr(
    oracle: "_DjangoReceiverOracle", expr: ast.expr,
) -> "tuple[str, Symbol | None] | None":
    """``(kind, model)`` when ``expr`` denotes a Django manager or QuerySet on
    TYPED evidence, else ``None``. The adjudicator for WI-valav's getters.

    Admitted, recursively:

    * a manager root the oracle reaches from a RESOLVED root
      (``self.all_fees``, ``self.event.seats``, ``Checkin.all``) -- the
      ``"accessor_name"`` provenance is refused, because typing a SECOND name
      off a first name-only guess compounds weak evidence (the getter's name
      would then feed the name-only rule itself);
    * the ``.objects`` marker, on any root, exactly as WI-sozoj trusts it;
    * a related manager CALLED with only ``manager=`` --
      ``self.all_fees(manager='objects')`` is Django's
      ``RelatedManager.__call__``, which returns the same relation's manager
      (the pretix shape: ``Order.fees``, ``Order.positions``,
      ``OrderPosition.checkins``, ``Customer.stored_addresses``);
    * a member in the ORM's :data:`TYPE_PRESERVING_MEMBERS` row called on any
      of the above, which is a QuerySet (``self.tokens.filter(active=True)``).

    Everything else is refused -- ``.count()``, ``.exists()``, ``.first()``,
    ``.get()`` return an int, a bool or an INSTANCE, not a manager.
    """
    if isinstance(expr, ast.Attribute):
        if expr.attr == "objects":
            return "manager", oracle.manager_model(expr)
        kind, provenance = oracle.manager_root_provenance(expr)
        if kind is None or provenance != "typed_root":
            return None
        return kind, oracle.manager_model(expr)
    if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)):
        return None
    if (
        not expr.args
        and len(expr.keywords) == 1
        and expr.keywords[0].arg == "manager"
    ):
        called = _django_manager_expr(oracle, expr.func)
        return called if called is not None and called[0] == "related" else None
    if expr.func.attr in TYPE_PRESERVING_MEMBERS.get(DJANGO_ORM_MODULE, ()):
        inner = _django_manager_expr(oracle, expr.func.value)
        return ("queryset", inner[1]) if inner is not None else None
    return None


def _collect_django_property_managers(
    file_analyses: dict[Path, "FileAnalysis"],
    index: DjangoRelationIndex,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> None:
    """Admit Django MODEL properties whose getter returns a manager or a
    QuerySet into ``index.property_managers`` (WI-valav).

    WHY A SEPARATE PASS, AFTER THE INDEX. The question is about the getter's
    RETURN EXPRESSION -- ``self.all_fees(manager='objects')`` is a manager
    only because ``OrderFee.order`` declares ``related_name="all_fees"``,
    possibly in another file -- so it is answered by the same
    :class:`_DjangoReceiverOracle` every other Django receiver goes through,
    which needs the finished relation index and ``model_ids``.
    ``_build_property_getter_index`` (WI-gubar) indexes getter SYMBOLS, which
    carry no body; the body is what is adjudicated, so it is read here.

    MODEL CLASSES ONLY. The name-only half of the rule widens with this map,
    and a property on a view or a form says nothing about the schema.

    A FIXED POINT, MONOTONE. A getter may return another admitted property
    (``return self.paid_fees.exclude(...)``); each round can only ADD entries
    and an entry is never revised, so the loop ends on ``changed``. The round
    cap is the guard against a pathological tree, as in
    :func:`_collect_django_setup_fields`.
    """
    units: list[tuple[
        Symbol, list[tuple[str, str, ast.expr]], Callable[[str], Symbol | None],
    ]] = []
    for analysis in file_analyses.values():
        if not isinstance(analysis.tree, ast.Module):  # pragma: no cover - always ast.parse output
            continue
        counts = _class_name_counts(analysis.tree)
        resolve_name = _make_class_name_resolver(
            analysis.symbol_by_name, analysis.imports, global_symbols,
            counts, resolver,
        )
        for node in walk_module(analysis.tree):
            if not isinstance(node, ast.ClassDef):
                continue
            sym = analysis.class_symbol_by_node_id.get(id(node))
            # The same twin guard as the index's own per-file pass.
            if (
                sym is None or counts.get(node.name, 0) != 1
                or sym.id not in index.model_ids
            ):
                continue
            getters: list[tuple[str, str, ast.expr]] = []
            for stmt in node.body:
                if not (
                    isinstance(stmt, ast.FunctionDef)
                    and stmt.args.args
                    and any(_is_property_getter_decorator(d) for d in stmt.decorator_list)
                ):
                    continue
                value = _single_return_value(stmt)
                if value is not None:
                    getters.append((stmt.name, stmt.args.args[0].arg, value))
            if getters:
                units.append((sym, getters, resolve_name))
    changed = True
    rounds = 0
    while changed and rounds < 4:
        changed = False
        rounds += 1
        for sym, getters, resolve_name in units:
            owned = index.property_managers.setdefault(sym.id, {})
            for name, self_name, value in getters:
                if name in owned:
                    continue
                # The getter's first parameter denotes the instance, whatever
                # it is called; ``self`` is the oracle's own spelling of that.
                var_types: dict[str, Symbol] = (
                    {} if self_name == "self" else {self_name: sym}
                )
                oracle = _DjangoReceiverOracle(index, var_types, sym, resolve_name)
                hit = _django_manager_expr(oracle, value)
                if hit is not None:
                    owned[name] = hit
                    changed = True
    index.property_managers = {
        cls_id: owned for cls_id, owned in index.property_managers.items() if owned
    }
    kinds: dict[str, set[str]] = {}
    for owned in index.property_managers.values():
        for name, (kind, _model) in owned.items():
            kinds.setdefault(name, set()).add(kind)
    # A name two models declare with different kinds keeps no write surface
    # under the name-only rule: ``"queryset"`` emits the shared ORM method set
    # and nothing a RelatedManager alone has.
    index.property_kinds_by_name = {
        name: next(iter(found)) if len(found) == 1 else "queryset"
        for name, found in kinds.items()
    }


#: The methods a Django/unittest test class builds its fixture in (WI-zamud).
#: ``setUp`` runs per test, ``setUpTestData`` / ``setUpClass`` once per class
#: and bind on ``cls``; ``asyncSetUp`` is IsolatedAsyncioTestCase's. An
#: ORDINARY helper method is deliberately absent: a field first assigned in
#: ``_make_order()`` is not a class-level fixture, and inheriting it into every
#: subclass would be a confidently-wrong answer rather than a missing one.
DJANGO_SETUP_METHODS = frozenset({
    "setUp", "setUpTestData", "setUpClass", "asyncSetUp",
})


def _collect_django_setup_fields(
    file_analyses: dict[Path, "FileAnalysis"],
    index: DjangoRelationIndex,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> None:
    """Bind ``self.<f>`` / ``cls.<f>`` assigned in a setUp-family method to the
    Django model the right-hand side yields, into ``index.instance_field_types``.

    WHY A SEPARATE PASS. ``_collect_class_field_maps`` reads ``__init__`` and
    resolves ``ClassName()``; neither reaches a test fixture, whose field is
    assigned in ``setUp`` from ``Organizer.objects.create(...)`` -- a MANAGER
    call, which only :class:`DjangoRelationIndex` can type. That index is built
    after the field maps, so this runs after IT rather than widening a
    collector that cannot see what it would need.

    WHY A FIXED POINT. A fixture is usually built in layers --
    ``self.orga = Organizer.objects.create(...)`` then
    ``self.event = self.orga.events.create(...)`` -- so the second assignment
    is typeable only once the first has been recorded. Iterating to a fixed
    point (bounded, since each round can only ADD bindings) resolves a chain of
    any depth without ordering the scan by hand. The same shape already types
    ``model_ids`` in :func:`_collect_django_relation_index`.

    NO INHERITANCE IS APPLIED HERE. The map stays per-declaring-class and
    :meth:`DjangoRelationIndex.fixture_field_model` walks the lineage at
    lookup, so a subclass that REASSIGNS a base's fixture field to a different
    model wins on its own entry rather than being merged with the base's answer at build time, which would make
    the two indistinguishable.
    """
    units: list[tuple[
        Symbol,
        list[ast.FunctionDef | ast.AsyncFunctionDef],
        Callable[[str], Symbol | None],
    ]] = []
    for analysis in file_analyses.values():
        if not isinstance(analysis.tree, ast.Module):  # pragma: no cover - always ast.parse output
            continue
        counts = _class_name_counts(analysis.tree)
        resolve_name = _make_class_name_resolver(
            analysis.symbol_by_name, analysis.imports, global_symbols,
            counts, resolver,
        )
        for node in walk_module(analysis.tree):
            if not isinstance(node, ast.ClassDef):
                continue
            sym = analysis.class_symbol_by_node_id.get(id(node))
            # The field maps are keyed by SHORT class name, so for a
            # same-short-name class in one file the map could be the wrong
            # twin's -- refused exactly as WI-supat refuses the receiver-type id.
            if sym is None or counts.get(node.name, 0) > 1:
                continue
            setups = [
                m for m in node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                and m.name in DJANGO_SETUP_METHODS
            ]
            if setups:
                units.append((sym, list(setups), resolve_name))
    if not units:
        return
    changed = True
    rounds = 0
    # Four rounds bounds a fixture chain four hops deep. Each round can only
    # add bindings, so the loop terminates on ``changed`` in practice; the
    # count is the guard against a pathological tree, not the normal exit.
    while changed and rounds < 4:
        changed = False
        rounds += 1
        for sym, setups, resolve_name in units:
            # ``cls`` denotes the test class inside ``setUpTestData`` /
            # ``setUpClass`` exactly as ``self`` does in ``setUp``; seeding it
            # into ``var_types`` lets ONE oracle answer both without inspecting
            # decorators. The dict is shared by reference with the oracle, so a
            # local bound below is a manager root for the statements after it.
            var_types: dict[str, Symbol] = {"cls": sym}
            oracle = _DjangoReceiverOracle(index, var_types, sym, resolve_name)
            for method in setups:
                assigns = sorted(
                    (n for n in ast.walk(method) if isinstance(n, ast.Assign)),
                    key=lambda n: n.lineno,
                )
                for stmt in assigns:
                    if not isinstance(stmt.value, ast.Call):
                        continue
                    for target in stmt.targets:
                        # ``self.o, created = ...get_or_create()`` -- the tuple
                        # form binds the FIRST element only, which is the
                        # instance; the second is a bool. Sliced rather than
                        # indexed so the degenerate ``() = f()`` yields no slot
                        # and needs no unreachable guard of its own.
                        unpacked = isinstance(target, ast.Tuple)
                        slots = (
                            target.elts[:1]
                            if isinstance(target, ast.Tuple) else [target]
                        )
                        model = oracle.instance_from_call(
                            stmt.value, unpacked=unpacked,
                        )
                        if model is None:
                            continue
                        for slot in slots:
                            if isinstance(slot, ast.Name):
                                var_types[slot.id] = model
                            elif (
                                isinstance(slot, ast.Attribute)
                                and isinstance(slot.value, ast.Name)
                                and slot.value.id in ("self", "cls")
                            ):
                                fields = index.instance_field_types.setdefault(
                                    sym.id, {},
                                )
                                if fields.get(slot.attr) is not model:
                                    fields[slot.attr] = model
                                    changed = True



def _index_django_relations_in_file(
    index: DjangoRelationIndex,
    tree: ast.Module,
    analysis: FileAnalysis,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    classes_by_short_name: dict[str, dict[str, Symbol]],
) -> None:
    """One file's class bodies into ``index`` (the per-file half of
    :func:`_collect_django_relation_index`).

    A relation field's TARGET is resolved the way Django resolves it, in the
    declaring file: a Name through that file's imports (or its own classes),
    an ``mod.Cls`` attribute through a module import, ``"self"`` to the
    declaring class, and a string ``"X"`` / ``"app.X"`` to the local class
    ``X``, else the imported ``X``, else the ONE class named ``X`` in the
    whole repository -- two candidates refuse, since guessing would attach
    accessors to the wrong twin (the WI-supat rule). ``related_name="+"``
    (no reverse accessor) and a ``%(class)s`` / ``%(app_label)s``
    placeholder (an abstract base whose concrete names this pass does not
    expand) register nothing.

    A class whose short name occurs twice in its file is skipped, exactly as
    the class field maps skip it: a bare or string reference to that name
    (``_class_named``) could mean either twin.
    """
    counts = _class_name_counts(tree)
    local_symbols = analysis.symbol_by_name
    imports = analysis.imports
    module_imports = analysis.module_imports

    def _class_named(name: str) -> Symbol | None:
        sym = local_symbols.get(name)
        if sym is not None:
            if sym.kind == "class" and counts.get(name, 0) == 1:
                return sym
            return None
        if name in imports:
            module, original = imports[name]
            found = _lookup_symbol_by_module(
                global_symbols, module, original, resolver=resolver,
            )
            return found if found is not None and found.kind == "class" else None
        return None

    def _class_expr(expr: ast.expr, owner: Symbol) -> Symbol | None:
        if isinstance(expr, ast.Name):
            return _class_named(expr.id)
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id in module_imports
        ):
            found = _lookup_symbol_by_module(
                global_symbols, module_imports[expr.value.id], expr.attr,
                resolver=resolver,
            )
            return found if found is not None and found.kind == "class" else None
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            if expr.value == "self":
                return owner
            short = expr.value.rpartition(".")[2]
            local = _class_named(short)
            if local is not None:
                return local
            candidates = classes_by_short_name.get(short, {})
            if len(candidates) == 1:
                return next(iter(candidates.values()))
        return None

    for node in walk_module(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        owner = analysis.class_symbol_by_node_id.get(id(node))
        if owner is None or counts.get(node.name, 0) != 1:
            continue
        index.class_by_id[owner.id] = owner
        methods = {
            stmt.name for stmt in node.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if methods:
            index.class_methods[owner.id] = methods
        bases = [
            base for base in (_class_expr(b, owner) for b in node.bases)
            if base is not None
        ]
        if bases:
            index.project_bases[owner.id] = bases
        if any(
            base in DJANGO_MODEL_BASES
            for base in ((owner.meta or {}).get("base_classes") or [])
        ):
            index.model_ids.add(owner.id)
        for stmt in node.body:
            if not (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Call)
            ):
                continue
            attr = stmt.targets[0].id
            call = stmt.value
            callee = _dotted_import_binding(call.func, imports, module_imports)
            if callee is not None and callee.startswith("django.db.models."):
                # Any ``django.db.models`` field or manager on the body
                # verifies the class as a model.
                index.model_ids.add(owner.id)
            relation = _django_relation_shape(callee)
            if relation is None:
                if _is_django_manager_constructor(call, callee) and attr != "objects":
                    index.manager_names.setdefault(owner.id, set()).add(attr)
                continue
            target_expr: ast.expr | None = call.args[0] if call.args else next(
                (kw.value for kw in call.keywords if kw.arg == "to"), None,
            )
            target = _class_expr(target_expr, owner) if target_expr is not None else None
            if target is None:
                continue
            if relation in ("fk", "o2o"):
                index.relation_fields.setdefault(owner.id, {})[attr] = target
            if relation == "o2o":
                continue
            if relation == "m2m":
                index.related_managers.setdefault(owner.id, {})[attr] = target
            related_name = next(
                (
                    kw.value.value for kw in call.keywords
                    if kw.arg == "related_name"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ),
                None,
            )
            if related_name == "+" or (related_name is not None and "%(" in related_name):
                continue
            accessor = related_name or f"{node.name.lower()}_set"
            index.related_managers.setdefault(target.id, {})[accessor] = owner


def _assigned_names(block_nodes: list[ast.AST]) -> set[str]:
    """Bare names ASSIGNED anywhere in this block, however they were assigned.

    Feeds :meth:`_DjangoReceiverOracle._refuted_by_a_known_owner`, which needs
    to tell "the walker typed nothing because it had nothing to go on" (a
    parameter) from "the walker looked at the binding and declined" (``label =
    Order.LABELS.get("a")``, ``o3 = qs.first()``). Only the first may fall
    through to the name-only accessor rule; the second is a refusal already
    made, and re-deciding it by name would silently overturn it.

    Deliberately order-independent and over-inclusive: a single pre-pass over
    the whole block, every binding form, no attempt to respect flow. Being
    over-inclusive here costs REACH and never costs precision, which is the
    safe direction for a gate.
    """
    names: set[str] = set()
    for node in block_nodes:
        for sub in ast.walk(node):
            targets: list[ast.expr] = []
            # ONLY value bindings whose RHS the walker evaluated and declined
            # to type. A ``for`` target, a comprehension target and a ``with``
            # target are NOT included: the walker never types those, so their
            # presence would mean "we never look here", not "we looked and
            # failed" — and refusing on them costs real model instances
            # (``for event in qs: event.seats.filter(...)``).
            if isinstance(sub, ast.Assign):
                targets = list(sub.targets)
            elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                targets = [sub.target]
            elif isinstance(sub, ast.NamedExpr):
                targets = [sub.target]
            for tgt in targets:
                names.update(_bound_names(tgt))
    return names


def _bound_names(target: ast.expr) -> set[str]:
    """The names a target expression actually BINDS.

    ``d[k] = v`` binds neither ``d`` nor ``k``; ``a.b = v`` binds neither ``a``
    nor ``b``. Taking every ``Name`` leaf of the target subtree would collect
    those too, so ``self._cache[item, subevent] = x`` would register ``self``,
    ``item`` and ``subevent`` as assigned and refuse ``item``, a plain
    parameter, at its next use.
    """
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        return {n for elt in target.elts for n in _bound_names(elt)}
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    # Subscript / Attribute mutate an existing object; they bind nothing.
    return set()


def _is_super_call(expr: ast.expr) -> bool:
    """``super()`` -- the receiver of the Django override's own write."""
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "super"
        and not expr.args
    )


def _super_call_class(
    receiver: ast.expr,
    caller: Symbol,
    caller_locals: frozenset[str],
    caller_decorators: set[str | None],
) -> str | None:
    """The class whose PARENTS a ``super().m()`` call is made on: the short
    name of the class the calling method is declared in, when ``receiver`` is
    ``super()`` or ``super(C, self)`` / ``super(C, cls)`` with ``C`` that
    class, written directly in a method that has the instance (or class) it
    needs. ``None`` otherwise: a ``super()`` in a nested function or a
    ``@staticmethod`` has neither, and ``super(Other, self)`` starts its walk
    above a class the call site names, which a stub cannot say."""
    if not (
        isinstance(receiver, ast.Call)
        and isinstance(receiver.func, ast.Name)
        and receiver.func.id == "super"
        and "super" not in caller_locals
        and caller.kind == "method"
        and "staticmethod" not in caller_decorators
        and caller.qualified_name
        and "." in caller.qualified_name
    ):
        return None
    enclosing = caller.qualified_name.split(".")[-2]
    if not receiver.args and not receiver.keywords:
        return enclosing
    first = receiver.args[0] if len(receiver.args) == 2 else None
    second = receiver.args[1] if len(receiver.args) == 2 else None
    if (
        isinstance(first, ast.Name) and first.id == enclosing
        and isinstance(second, ast.Name) and second.id in caller_locals
    ):
        return enclosing
    return None


class _DjangoReceiverOracle:
    """The per-code-block half of the Django manager question.

    :class:`DjangoRelationIndex` knows which CLASSES own which accessors; this
    object knows which EXPRESSIONS in the current block denote an instance of
    which class -- ``self`` (the enclosing class), a Name the walker typed
    (``var_types``: a constructor, an annotated parameter, an instance the
    method below bound), and a forward relation field on either
    (``self.order``, ``order.event``), recursively, one declared hop at a
    time. Built once per block so it shares the block's live ``var_types``.

    It is passed DOWN into :func:`_receiver_type` as the ``manager_root``
    callable, the way ``ctor_type`` is, rather than read from a global:
    the answer depends on block state.
    """

    __slots__ = ("assigned_names", "enclosing_class", "index", "resolve_class_name", "var_types")

    def __init__(
        self,
        index: DjangoRelationIndex,
        var_types: dict[str, Symbol],
        enclosing_class: Symbol | None,
        resolve_class_name: Callable[[str], Symbol | None],
        assigned_names: "set[str] | None" = None,
    ) -> None:
        self.index = index
        self.var_types = var_types
        self.enclosing_class = enclosing_class
        self.resolve_class_name = resolve_class_name
        #: Names ASSIGNED in this block. A name here but absent from
        #: ``var_types`` is one the walker looked at and declined to type,
        #: which is evidence AGAINST — categorically unlike a parameter the
        #: walker never had an input for. Defaults empty so a caller that does
        #: not supply it loses precision, never gains reach.
        self.assigned_names = assigned_names or set()

    def instance_class(self, expr: ast.expr) -> Symbol | None:
        """The project class ``expr`` is an INSTANCE of, or ``None``."""
        if isinstance(expr, ast.Name):
            if expr.id == "self":
                return self.enclosing_class
            return self.var_types.get(expr.id)
        if _is_super_call(expr):
            # ``super()`` denotes the SAME instance as ``self``; only the
            # method lookup starts further up the MRO. One home, so the
            # manager path and the write path cannot disagree about it.
            return self.enclosing_class
        if isinstance(expr, ast.Attribute):
            owner = self.instance_class(expr.value)
            if owner is None:
                return None
            # DECLARED RELATION FIRST, inferred fixture binding only on a miss
            # (WI-zamud). A ``ForeignKey`` the model states outranks a binding
            # inferred from a test's setUp body, so a fixture field that happens
            # to share a name with a real relation cannot shadow it.
            declared = self.index.relation_target(owner, expr.attr)
            if declared is not None:
                return declared
            return self.index.fixture_field_model(owner, expr.attr)
        return None

    def _class_root(self, expr: ast.expr) -> Symbol | None:
        """A bare Name that denotes a project CLASS (not a typed instance)."""
        if not isinstance(expr, ast.Name) or expr.id == "self" or expr.id in self.var_types:
            return None
        return self.resolve_class_name(expr.id)

    def manager_root(self, expr: ast.expr) -> str | None:
        """``"related"`` for ``<instance>.<accessor>``, ``"manager"`` for
        ``<Model>.<manager>``, else ``None``. A model property the index
        admitted (WI-valav) answers with the kind its getter returns, which
        adds ``"queryset"`` for a getter that returns a QuerySet chain.

        KIND ONLY. :meth:`manager_root_provenance` answers the second question --
        how the answer was reached -- and every caller here wants only the kind,
        so widening this signature would make several call sites unpack a tuple
        they never read.
        """
        return self.manager_root_provenance(expr)[0]

    def manager_root_provenance(self, expr: ast.expr) -> tuple[str | None, str | None]:
        """``(kind, provenance)`` -- :meth:`manager_root`'s answer, plus HOW it
        was reached: ``"typed_root"`` when a resolved class owned the accessor or
        manager, ``"accessor_name"`` when nothing was known about the root and
        the answer came from the accessor NAME alone. ``None`` when the kind is.

        THE DISTINCTION IS LOAD-BEARING, NOT DECORATIVE. Both paths fill the same
        MODULE slot, so nothing downstream can tell them apart from the ``dst``
        -- and only the second rests on a name. A clean security verdict that
        stops disclosing an untyped receiver *because of the second* is a quieter
        verdict on weaker evidence, which is the false-all-clear direction. So
        the provenance is stamped on ``resolution_quality``, the registered axis
        for a resolution MECHANISM (as ``chained_return_type`` is, rather than
        ``call_construct``; INV-tadup), and :func:`accessor_name_receiver_sites` in
        ``verify_claims`` reads it back to keep the disclosure alive.
        """
        if not isinstance(expr, ast.Attribute):  # pragma: no cover - both callers narrow to Attribute first
            return None, None
        cls = self._class_root(expr.value)
        if cls is not None:
            if self.index.is_manager_name(cls, expr.attr):
                return "manager", "typed_root"
            return None, None
        owner = self.instance_class(expr.value)
        if owner is not None:
            if self.index.accessor_model(owner, expr.attr) is not None:
                return "related", "typed_root"
            # WI-valav: a property the class (or a project base) owns whose
            # getter returns a manager or a QuerySet. Consulted only AFTER the
            # declared accessor, so a declaration always wins over an inferred
            # getter return.
            prop = self.index.property_manager(owner, expr.attr)
            if prop is not None:
                return prop[0], "typed_root"
            return None, None
        if not self._refuted_by_a_known_owner(expr.value):
            # A declared accessor on a root nothing is known about (INV-mumov).
            # The typed paths above reach the index only through
            # ``instance_class``, so without this a bare parameter
            # (``event.seats.filter(...)``) or an unresolved dotted path
            # (``request.event.seats``) would never consult it at all.
            #
            # The rule is keyed on this project's Django declarations, not on
            # name shapes: the name must be one THIS project declares, so the
            # rule is silent in a repository with no Django models rather than
            # merely unlikely to fire. A root with positive evidence AGAINST it
            # is still refused: see :meth:`_refuted_by_a_known_owner`.
            if self.index.declares_accessor_anywhere(expr.attr):
                return "related", "accessor_name"
            # WI-valav: the same rule for a model PROPERTY the index admitted on
            # its return expression -- a name this project's models declare as
            # manager-valued, with the same disclosure. A getter the pass
            # refused never enters this map, so its name types nothing here.
            prop_kind = self.index.property_kinds_by_name.get(expr.attr)
            if prop_kind is not None:
                return prop_kind, "accessor_name"
        return None, None

    def _refuted_by_a_known_owner(self, expr: ast.expr) -> bool:
        """Is there positive evidence AGAINST treating ``expr`` as a model instance?

        ``ev.foo`` where ``ev`` IS an ``Event`` and ``Event`` declares no
        ``foo``: the owner resolved and the relation was looked up and absent.
        That is evidence against, and it is categorically different from
        ``event`` -- an untyped parameter, about which nothing is known either
        way. Only the latter may fall through to the name-only rule; loosening
        the former would be the false-all-clear direction (a gate may be
        tightened on silence, never opened on it).
        """
        if isinstance(expr, ast.Call):
            # A call the resolver already declined to type. "Tried and failed"
            # is evidence; only "never had an input" is silence.
            return True
        if isinstance(expr, ast.Name):
            if expr.id == "self":
                # We are always inside SOME class; reaching here means the
                # enclosing class did not resolve. Tried and failed.
                return True
            # ASYMMETRY, DELIBERATE: this consults
            # ``assigned_names`` while the Attribute branch below does not, so
            # ``device.events`` is refused when ``device`` was assigned while
            # ``device.organizer.events`` is allowed. The check exists for one
            # failure class -- a Name bound to a NON-model (``label =
            # Order.LABELS.get("a")``) -- which is always one hop. Propagating
            # it down deeper chains would refuse real sites to catch a shape
            # not seen in practice, and "assigned but untyped" is weak evidence:
            # the walker types very few bindings, so most of them mean nothing.
            # Compounding a weak signal across hops would refuse on silence.
            return expr.id in self.assigned_names and expr.id not in self.var_types
        if isinstance(expr, ast.Attribute):
            # Reached only when ``instance_class(expr)`` already returned None.
            # If the OWNER one hop up resolved, the relation was looked up on a
            # known class and was absent: evidence against. ``self.ex`` lands
            # here and is handled by this same rule, since
            # ``instance_class(Name("self"))`` is the enclosing class.
            if self.instance_class(expr.value) is not None:
                return True
            # A chain of ANY depth rooted at ``self`` whose enclosing class did
            # not resolve (an ambiguous short name, say): the field map was
            # consulted and gave nothing, so this is a failure and not an
            # absence, at every hop and not only the first.
            base: ast.expr = expr
            while isinstance(base, ast.Attribute):
                base = base.value
            return (
                isinstance(base, ast.Name)
                and base.id == "self"
                and self.enclosing_class is None
            )
        return False

    def manager_model(self, expr: ast.expr) -> Symbol | None:
        """The model whose instances the manager at ``expr`` yields: the class
        for ``<Model>.objects`` / ``<Model>.<manager>`` (a verified model
        only), the accessor's model for a related manager."""
        if not isinstance(expr, ast.Attribute):
            return None
        cls = self._class_root(expr.value)
        if cls is not None:
            if cls.id in self.index.model_ids and (
                expr.attr == "objects" or self.index.is_manager_name(cls, expr.attr)
            ):
                return cls
            return None
        owner = self.instance_class(expr.value)
        if owner is None:
            return None
        model = self.index.accessor_model(owner, expr.attr)
        if model is not None:
            return model
        prop = self.index.property_manager(owner, expr.attr)
        return prop[1] if prop is not None else None

    def model_instance(self, expr: ast.expr) -> Symbol | None:
        """The Django MODEL class ``expr`` is an instance of, or ``None``.

        The gate on the ORM instance-write re-key (WI-gamas). ``model_ids`` is
        the repo-wide lineage -- a ``models.Model`` base, a
        ``django.db.models`` field, or a project base that is one -- so a
        class that is a model only TRANSITIVELY (``Order(LoggedModel)``)
        answers here, which a direct-dotted-base test (``DJANGO_MODEL_BASES``)
        would refuse. A ``ModelForm`` declares ``forms.CharField``, is not in
        ``model_ids``, and keeps its untyped ``save``.
        """
        cls = self.instance_class(expr)
        return cls if cls is not None and cls.id in self.index.model_ids else None

    def super_write_owner(self, method: str) -> Symbol | None:
        """The model class whose ``super().<method>()`` IS the ORM write.

        ``None`` when the enclosing class is not a model, and when a PROJECT
        base defines ``method``: there the call reaches that base's override,
        whose own ``super()`` call carries the write, so counting both would
        report one logical write twice (e.g. ``OrderPosition`` /
        ``CartPosition`` over an ``AbstractPosition`` that overrides ``save``).
        """
        cls = self.enclosing_class
        if cls is None or cls.id not in self.index.model_ids:
            return None
        if self.index.defines_in_bases(cls, method):
            return None
        return cls

    def instance_from_call(self, call: ast.Call, *, unpacked: bool) -> Symbol | None:
        """The model instance ``call`` returns, walking QuerySet-returning hops
        back to the manager root: ``Order.objects.filter(...).first()`` and
        ``order.payments.get(...)`` both bind; ``Order.LABELS.get(k)`` does not."""
        func = call.func
        if not isinstance(func, ast.Attribute):
            return None
        members = (
            DJANGO_ORM_INSTANCE_TUPLE_METHODS if unpacked
            else DJANGO_ORM_INSTANCE_RETURNING_METHODS
        )
        if func.attr not in members:
            return None
        root: ast.expr = func.value
        preserving = TYPE_PRESERVING_MEMBERS.get(DJANGO_ORM_MODULE, ())
        while (
            isinstance(root, ast.Call)
            and isinstance(root.func, ast.Attribute)
            and root.func.attr in preserving
        ):
            root = root.func.value
        return self.manager_model(root)


def _extract_edges(
    tree: ast.AST,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str] | None = None,
    resolver: "SymbolResolver | None" = None,
    _sym_by_path_name: dict[tuple[str, str], Symbol] | None = None,
    *,
    run_id: str,
    nested_by_parent_id: dict[str, dict[str, Symbol]] | None = None,
    func_symbol_by_node_id: dict[int, Symbol] | None = None,
    class_symbol_by_node_id: dict[int, Symbol] | None = None,
    enclosing_func_id: dict[str, str] | None = None,
    local_names_by_func_id: dict[str, frozenset[str]] | None = None,
    method_to_enclosing_class_id: dict[str, str] | None = None,
    methods_by_class_id: dict[str, dict[str, Symbol]] | None = None,
    local_classes_by_func_id: dict[str, dict[str, Symbol]] | None = None,
    module_to_file_id: dict[str, str] | None = None,
    property_getter_by_path_name: dict[tuple[str, str], Symbol] | None = None,
    interprocedural_param_types: dict[tuple[str, int], str] | None = None,
    class_maps: tuple[
        dict[str, dict[str, Symbol]],
        dict[str, frozenset[str]],
        dict[str, dict[str, str]],
    ] | None = None,
    field_maps_by_class_id: tuple[
        dict[str, dict[str, Symbol]], dict[str, dict[str, str]],
    ] | None = None,
    django_index: DjangoRelationIndex | None = None,
    imports_by_path: dict[str, dict[str, tuple[str, str]]] | None = None,
    call_resolver: "SymbolResolver | None" = None,
    own_imports_by_func_id: dict[str, _ImportTables] | None = None,
) -> list[Edge]:
    """Extract call and instantiation edges from an AST.

    Resolves both local and cross-file calls/instantiations.

    Handles:
    - Direct calls: helper(), ClassName()
    - Self method calls: self.method()
    - Self field method calls: self.field.method() (using field type inference from __init__)
    - Module-qualified calls: module.ClassName(), module.func()
    - Variable method calls: variable.method() (types from the sources below)

    Type inference sources:
    1. Direct constructor calls: stub = Client() → var_types['stub'] = Client
    2. Return type annotations: stub = get_client() where get_client() -> Client
       → var_types['stub'] = Client (requires annotation on the function)
    3. Parameter type annotations: def f(session: Session) → param maps to Session
    4. CALL-SITE argument types for UNANNOTATED parameters (INV-fibis):
       ``(callee id, position) -> external type``, precomputed across the whole
       repository by :func:`_collect_call_site_param_types` and admitted only
       where every observed call site agreed. Ranked last deliberately — an
       annotation and an in-repo class are both better evidence and both win.

    Field type inference tracks self.field assignments in __init__ from typed params
    and constructor calls.

    Args:
        tree: The parsed AST
        local_symbols: Symbols defined in this file
        imports: Symbol imports (from X import Y)
        global_symbols: All symbols across the project
        module_imports: Module imports (import X, import X as Y)
        resolver: Optional SymbolResolver for efficient cross-file lookups
            made by the edges that are not calls (decorators, signal
            receivers, function references, module attribute references)
        call_resolver: the module lookup of this file's CALLS and of the
            typing that feeds them (``_ImportedFileResolver``: the exact file
            an import names, ADR-0064); ``resolver`` when not given
        own_imports_by_func_id: each function's own imports
            (:func:`_extract_scoped_imports`). While a function's body is
            walked, ``imports`` and ``module_imports`` are rebound to what that
            function reads (:func:`_function_import_tables`), so every helper
            below that reads them sees the function's view, and the file's
            tables are restored after it.
    """
    if call_resolver is None:
        call_resolver = resolver
    # tree comes from ast.parse (mode="exec") → always an ast.Module; the
    # ast.AST annotation is loose (FileAnalysis.tree is ast.AST). Narrow it here
    # so the tree.body scans below type-check, without tightening the signature
    # (which would cascade to the ast.AST-typed call sites).
    assert isinstance(tree, ast.Module)
    if module_imports is None:  # pragma: no cover
        module_imports = {}
    # The file's tables, kept apart: ``imports`` and ``module_imports`` are
    # this pass's own copies, whose CONTENTS the walk below swaps to a
    # function's view and back (the names are never rebound, so every helper
    # defined below reads the current view).
    _file_import_tables: _ImportTables = (dict(imports), dict(module_imports))
    imports = dict(imports)
    module_imports = dict(module_imports)
    if nested_by_parent_id is None:  # pragma: no cover
        nested_by_parent_id = {}
    if func_symbol_by_node_id is None:  # pragma: no cover
        func_symbol_by_node_id = {}
    if class_symbol_by_node_id is None:  # pragma: no cover
        class_symbol_by_node_id = {}
    if enclosing_func_id is None:  # pragma: no cover
        enclosing_func_id = {}
    if local_names_by_func_id is None:  # pragma: no cover
        local_names_by_func_id = {}
    if method_to_enclosing_class_id is None:  # pragma: no cover
        method_to_enclosing_class_id = {}
    if methods_by_class_id is None:  # pragma: no cover
        methods_by_class_id = {}
    # The defs each function's frame binds: its nested functions (INV-mofav)
    # and the classes declared in its body. One table for the LEGB stack, so
    # a bare name inside a function reaches its local class the way it
    # reaches a nested helper; ``nested_by_parent_id`` alone stays the
    # closure-factory input, which is about returned FUNCTIONS only.
    frame_defs_by_func_id: dict[str, dict[str, Symbol]] = {
        _fid: dict(_defs) for _fid, _defs in nested_by_parent_id.items()
    }
    for _fid, _classes in (local_classes_by_func_id or {}).items():
        _frame = frame_defs_by_func_id.setdefault(_fid, {})
        for _cname, _csym in _classes.items():
            _put_class_body_def(_frame, _cname, _csym)
    # WI-kutal: the function/method Symbols by id, for the owner of the frame
    # that binds ``self`` (see :func:`_self_receiver_class_id`).
    _func_symbol_by_id: dict[str, Symbol] = {
        s.id: s for s in func_symbol_by_node_id.values()
    }
    if interprocedural_param_types is None:
        interprocedural_param_types = {}

    # WI-luhah: the per-function STATEMENT-bound shadow set that
    # `_enclosing_shadow` unions alongside the LEGB `local_names_by_func_id`.
    # Built here rather than threaded through FileAnalysis because everything
    # it needs (the tree + the node->symbol map) is already in scope, and the
    # set is a shadow concern local to edge extraction — the LEGB set it sits
    # beside must keep excluding def/class names for the lookup to work.
    _stmt_shadow_by_func_id: dict[str, frozenset[str]] = {}
    # INV-dulum: each function's VALUE bindings -- the frame half that decides
    # where an import / builtin meaning is not live. Same walk, same keys.
    _value_names_by_func_id: dict[str, frozenset[str]] = {}
    if func_symbol_by_node_id:
        for _snode in walk_module(tree):
            if not isinstance(_snode, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            _ssym = func_symbol_by_node_id.get(id(_snode))
            if _ssym is not None:
                _stmt_shadow_by_func_id[_ssym.id] = _collect_statement_binding_names(
                    list(ast.iter_child_nodes(_snode)),
                )
                _value_names_by_func_id[_ssym.id] = _collect_scope_value_names(
                    _snode, _stmt_shadow_by_func_id[_ssym.id],
                )

    # WI-supat: per-file class SHORT-NAME multiplicity. A receiver-type id
    # is only trustworthy when its short name resolves to a SINGLE in-file class:
    # with >=2 same-short-name classes the bare-name inference (symbol_by_name is
    # last-write-wins) that produced the receiver's type Symbol could have hit
    # the wrong twin, so the id is omitted and the linker falls back to the safe
    # name+guard path. Counts ClassDef nodes (nested included) so a nested
    # namesake also trips the gate. The ENCLOSING id needs no such gate — it comes
    # from the authoritative method->class map, not a name lookup.
    class_name_counts = _class_name_counts(tree)

    #: The file's class-root rule (file-unique short name, WI-supat; else
    #: the import-bound class), shared with WI-zamud's setUp pre-pass through
    #: :func:`_make_class_name_resolver` rather than restated here.
    _resolve_class_name = _make_class_name_resolver(
        local_symbols, imports, global_symbols, class_name_counts, resolver,
    )

    edges: list[Edge] = []

    def _emit_function_ref(name_node: ast.Name, caller: Symbol, stack: ScopeStack | None = None) -> None:
        """Emit a 'references' edge if *name_node* resolves to a function/method.

        Used for function references in non-call contexts: call arguments,
        dict values, variable assignments, and collection literals.
        """
        name = name_node.id
        # INV-mofav: enclosing-function scope wins over module scope, mirroring
        # Python's LEGB rule for bare names. Without this, a bare-name
        # reference to a nested helper resolves to a same-named top-level Symbol.
        symbol = _lexical_def(name, stack, local_symbols)
        if not symbol and name in imports:
            mod_name, original_name = imports[name]
            symbol = _lookup_symbol_by_module(
                global_symbols, mod_name, original_name, resolver=resolver
            )
        # Last-resort enclosing-scope lookup for a bare
        # reference to a helper defined in a grandparent enclosing function.
        # Additive — fires only when unresolved above.
        if symbol is None and stack is not None:
            symbol = stack.lookup_enclosing(name)
        if symbol and symbol.kind in ("function", "method"):
            edges.append(Edge.create(
                src=caller.id,
                dst=symbol.id,
                edge_type="references",
                line=name_node.lineno,
                evidence_type="function_reference",
                origin=PASS_ID,
                origin_run_id=run_id,
            ))

    module_level_vars: dict[str, Symbol] = {
        name: sym for name, sym in local_symbols.items()
        if sym.kind == "variable"
    }

    def _collect_local_bindings(
        func_node: ast.FunctionDef | ast.AsyncFunctionDef,
        include_import_aliases: bool = True,
    ) -> frozenset[str]:
        """Return names bound locally in *func_node* (params + body assignments).

        Used to detect shadows that suppress variable-reference edges.
        Walks the immediate scope only — nested function/class bodies are
        excluded so their locals don't mask the enclosing function's view.

        *include_import_aliases* (default True) controls whether a plain
        ``import X as Y`` alias counts as a binding. For the ``references``
        edges to module-level VARIABLES (``_emit_variable_refs``) it must — a
        local ``import foo as bar`` rebinds ``bar`` off a same-named module
        variable. For the WI-huhum ``module_attr_ref`` retarget it must NOT:
        there ``local_name`` IS a module alias (that is why it is in
        ``module_imports``), and a function-local ``import pkg.mod as m`` — a
        common shape (``m.CONST`` inside a test method) — is the
        alias we want to resolve, not a shadow of it. ``from``-import value
        rebinds and param/assignment shadows are still collected either way —
        EXCEPT that on the retarget path (``include_import_aliases=False``) a
        ``from``-import that is the binding in force (the function's import
        tables hold it for the name) is excluded, since it is what the read
        resolves through, not a value shadowing it: treating
        ``from pkg import sub as m; m.CONST`` as a shadow of itself leaves the
        read a phantom (INV-nuzas).
        """
        names: set[str] = set()
        for arg in func_node.args.args:
            names.add(arg.arg)
        for arg in func_node.args.posonlyargs:
            names.add(arg.arg)
        for arg in func_node.args.kwonlyargs:
            names.add(arg.arg)
        if func_node.args.vararg:
            names.add(func_node.args.vararg.arg)
        if func_node.args.kwarg:
            names.add(func_node.args.kwarg.arg)

        scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

        def _walk_scope(nodes: list[ast.AST]) -> None:
            for node in nodes:
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                elif isinstance(node, ast.Import):
                    if include_import_aliases:
                        for alias in node.names:
                            names.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        bound = alias.asname or alias.name
                        # INV-nuzas / INV-fahub (the binding in force): on the
                        # module_attr_ref retarget path
                        # (include_import_aliases=False), a ``from pkg import sub
                        # as m`` that IS the binding the read resolves through
                        # -- the import tables in force in this function hold it,
                        # as ``imports[m]``, or as ``module_imports[m]`` when a
                        # plain ``import pkg.sub as m`` names the same module --
                        # is the alias being read, NOT a value shadow. Excluding it lets the read
                        # ``m.attr`` retarget to the real in-tree symbol instead
                        # of a workspace-prefixed phantom external. A genuine
                        # value rebind (``from pkg import CONST as m``) does not
                        # match ``module_imports[m]`` and still shadows; a later
                        # ``m = ...`` reassignment re-adds ``m`` via the Store
                        # branch above, so it too correctly stays a shadow.
                        # Absolute imports only (level == 0): the node-derived
                        # target is exact per-alias; a relative co-referent
                        # import stays phantom (a safe miss, never a wrong edge).
                        if (
                            not include_import_aliases
                            and node.level == 0
                            and node.module is not None
                            and (
                                module_imports.get(bound)
                                == f"{node.module}.{alias.name}"
                                or imports.get(bound) == (node.module, alias.name)
                            )
                        ):
                            continue
                        names.add(bound)
                for child in ast.iter_child_nodes(node):
                    if not isinstance(child, scope_boundary):
                        _walk_scope([child])

        _walk_scope(list(ast.iter_child_nodes(func_node)))
        return frozenset(names)

    def _enclosing_shadow(caller_id: str) -> frozenset[str]:
        """The union of every STRICT enclosing function's locally-bound names
        (the LEGB ``local_names_by_func_id`` set — params / assignments /
        imports), plus their statement-bound names (WI-luhah, INV-fahub).

        A read ``m.attr`` (``_emit_module_attr_refs``) or bare ``m``
        (``_emit_variable_refs``) inside a NESTED function whose ``m`` is a
        closure-captured enclosing PARAM or local (a value, not the module alias)
        must not retarget to a module symbol. The nested scope's own
        ``_collect_local_bindings`` sees only its immediate bindings and misses
        the enclosing param, so thread the ``enclosing_func_id`` chain and union
        each ancestor's local names. The set also carries an enclosing plain-``import``
        alias, so a nested read of an enclosing *function-local* in-tree import
        stays phantom rather than resolving — an accepted, INV-fahub-safe
        over-approximation (a missed retarget, never a confidently-wrong edge).
        The union also over-shadows an enclosing ``global``/``nonlocal``-declared
        name (another INV-fahub-safe missed retarget).

        The LEGB set alone omits enclosing ``def``/``class`` statement names and
        ``except E as X`` handler names — deliberately, since the lookup resolves
        those to their ``NestedDef`` bindings directly — so each is also unioned
        from the dedicated ``_stmt_shadow_by_func_id`` shadow collector. Without
        it, an enclosing ``def cfg(): ...`` whose name collides with a module
        import alias would leave a nested ``cfg.CONFIG`` read
        confidently-wrong-RESOLVED against the module symbol.
        """
        names: set[str] = set()
        cur = enclosing_func_id.get(caller_id)
        while cur is not None:
            names |= local_names_by_func_id.get(cur, frozenset())
            names |= _stmt_shadow_by_func_id.get(cur, frozenset())
            cur = enclosing_func_id.get(cur)
        return frozenset(names)

    def _emit_variable_refs(
        body_nodes: list[ast.AST],
        caller_symbol: Symbol,
        local_bindings: frozenset[str] = frozenset(),
    ) -> None:
        """Emit ``references`` edges for bare-name reads of module-level variables.

        Walks *body_nodes* (skipping nested function/class scopes) and emits
        an edge for each ``ast.Name`` in Load context that resolves to a
        module-level variable Symbol and is not shadowed by a local binding.
        """
        scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

        def _walk(nodes: list[ast.AST]) -> None:
            for node in nodes:
                if (
                    isinstance(node, ast.Name)
                    and isinstance(node.ctx, ast.Load)
                    and node.id in module_level_vars
                    and node.id not in local_bindings
                ):
                    edges.append(Edge.create(
                        src=caller_symbol.id,
                        dst=module_level_vars[node.id].id,
                        edge_type="references",
                        line=node.lineno,
                        evidence_type="ast_name_read",
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))
                for child in ast.iter_child_nodes(node):
                    if not isinstance(child, scope_boundary):
                        _walk([child])

        _walk(body_nodes)

    def _emit_closure_factory_dispatch(
        func_node: ast.FunctionDef | ast.AsyncFunctionDef,
        caller_symbol: Symbol,
        inner_scope: dict[str, Symbol] | None,
    ) -> None:
        """Emit a ``dispatches_to`` edge for a returned directly-nested closure.

        A *closure factory* is a function ``F`` whose body contains
        ``return <bare-name>`` where ``<bare-name>`` resolves to one of F's own
        directly-nested ``FunctionDef`` / ``AsyncFunctionDef`` definitions (the
        canonical ``register_analyzer``-style decorator factory:
        ``def register(...): def decorator(func): ...; return decorator``).

        The returned inner closure is reachable whenever ``F`` is reached at its
        own call / decoration sites, but the reachability BFS in
        ``cli._REACHABILITY_EDGE_TYPES`` traverses only the call family plus
        ``dispatches_to`` / ``wraps`` — a ``return <closure>`` is none of those.
        Without this edge the nested closure has zero reachability in-edges and
        ``dead-code-maybe`` falsely flags it dead. We emit ``F -> nested`` of type ``dispatches_to`` with
        ``meta["dispatch_kind"] == "closure_factory"`` so the closure inherits
        F's reachability.

        Scope is narrow on purpose to avoid edge proliferation:

        * Only a *bare* ``ast.Name`` return target counts. A returned call
          (``return f()``), attribute (``return self.x``), parameter, or
          non-nested name emits NO edge — those are not "this function returns
          its own inner closure".
        * Resolution is keyed on ``inner_scope`` (``nested_by_parent_id`` for
          F's symbol id), so it can ONLY match F's directly-nested defs. A
          sibling top-level function of the same name is never matched because
          it lives in ``local_symbols``, not ``inner_scope``.
        * Returns are collected from F's direct body plus the bodies of simple
          ``if`` / ``try`` blocks nested directly inside it (the common
          early-return / try-fallthrough factory shapes), but NOT from nested
          function / class scopes (whose returns belong to a different ``F``).

        Per-target de-duplication is handled by ``Edge.edge_key`` (which keys on
        ``(src, dst, type)`` and excludes the line), so two return statements
        pointing at the same nested closure collapse to one logical edge
        downstream; we still avoid emitting duplicate ``Edge`` objects here by
        tracking the nested symbol ids already linked.
        """
        if not inner_scope:
            return
        scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

        def _direct_returns(nodes: list[ast.AST]) -> list[ast.Return]:
            """Collect ``Return`` nodes in F's own scope (descending if/try only)."""
            found: list[ast.Return] = []
            for node in nodes:
                if isinstance(node, ast.Return):
                    found.append(node)
                elif isinstance(node, (ast.If, ast.Try)):
                    # Descend into the control-flow block's own statement lists
                    # (body / orelse / handlers / finalbody) — these returns are
                    # still F's. ``ast.iter_child_nodes`` would also surface the
                    # condition expression, which never contains a top-level
                    # Return, so the scope_boundary guard below is sufficient.
                    for child in ast.iter_child_nodes(node):
                        if not isinstance(child, scope_boundary):
                            found.extend(_direct_returns([child]))
            return found

        linked: set[str] = set()
        for ret in _direct_returns(list(func_node.body)):
            value = ret.value
            if not isinstance(value, ast.Name):
                continue
            # ``inner_scope`` (``nested_by_parent_id[F]``) is populated only
            # from ``func_symbol_by_node_id`` values that are NOT methods (the
            # construction in ``_extract_file_analysis`` skips ``kind == "method"`` as a
            # value), so every entry is a ``kind == "function"`` nested def. We
            # therefore only need the presence check — a returned name that is
            # not a nested def (parameter, import, sibling top-level function,
            # attribute, call) is absent from ``inner_scope`` and yields None.
            nested = inner_scope.get(value.id)
            if nested is None:
                continue
            if nested.id in linked:
                continue
            linked.add(nested.id)
            edges.append(Edge.create(
                src=caller_symbol.id,
                dst=nested.id,
                edge_type="dispatches_to",
                line=ret.lineno,
                # The return is a bare function *reference* (not a call); the
                # dispatch SHAPE rides on ``meta['dispatch_kind']`` per the
                # axis-registry division of labor (evidence_type = inference
                # pathway; dispatch_kind = dispatch shape). Reusing the
                # registered ``function_reference`` evidence type avoids minting
                # a one-producer heavyweight ADR-0028 axis value.
                evidence_type="function_reference",
                origin=PASS_ID,
                origin_run_id=run_id,
                meta={"dispatch_kind": "closure_factory"},
            ))

    def _emit_module_attr_refs(
        block_nodes: list[ast.AST],
        caller_symbol: Symbol,
        local_bindings: frozenset[str] = frozenset(),
        value_shadowed: frozenset[str] = frozenset(),
    ) -> None:
        """Emit ``module_attr_ref`` edges for attribute reads on imported modules.

        Targets patterns like ``os.environ[...]``, ``sys.argv``, ``sys.path``:
        an imported module name followed by an attribute access that is NOT
        itself the callable of a function call (those are handled by the
        calls pipeline and matched against the YAML ``functions:``/``methods:``
        entries).  This emission pairs with ``attributes:`` entries in the
        io_primitives YAML catalog — without an edge to match, those entries
        would be dead metadata and ``io-boundaries`` would silently
        under-report env_read / ipc_send chains (WI-guhok).

        WI-huhum / INV-nuzas: when the imported module is IN-TREE and the
        attribute names a first-party module-level VARIABLE (``import
        authpkg.config as cfg; cfg.CONFIG``), emit a ``references`` edge to the
        real variable instead of a workspace-prefixed phantom ``external_symbol``.
        *local_bindings* carries the caller's own bound names so a
        param/local shadowing the module alias stays phantom (INV-fahub).

        INV-dulum: *value_shadowed* (the caller's
        :meth:`ScopeStack.value_shadowed`) suppresses the edge ENTIRELY. A
        parameter named ``os`` is a value, so ``os.environ`` on it is not the
        module's attribute at all -- a ``module_attr_ref`` for it would match
        the catalogue and mint an ``env_read`` boundary that does not exist. *local_bindings* cannot do this job: it
        only gates the in-tree retarget, and it folds enclosing IMPORTS in,
        which here would drop a real read through a lazily-imported module.
        """
        # Pre-collect Attribute-node ids that are the direct callee of a Call
        # so we can skip them below — `os.getenv("X")` already produces a
        # `calls` edge and doesn't need a redundant `module_attr_ref`.
        call_func_attr_ids = _collect_call_func_attr_ids(block_nodes)
        # INV-hopib: the call each attribute use is handed to, if any.
        attr_carriers = _collect_attr_carriers(block_nodes)
        # Scope-bounded walk (mirrors _emit_variable_refs): a nested
        # function/class body is a DIFFERENT scope with its own alias bindings
        # and its own _emit_module_attr_refs pass, so descending into it here
        # would (a) mis-attribute a nested read to THIS caller and (b) apply
        # this caller's shadow set to a name the nested scope may rebind — under
        # the WI-huhum retarget that mints a confidently-wrong RESOLVED
        # ``references`` edge (worse than a dead-end phantom). Reads
        # in nested scopes are emitted, correctly attributed, by their own passes.
        scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

        def _emit_one(sub: ast.Attribute) -> None:
            if id(sub) in call_func_attr_ids:
                return
            if not isinstance(sub.value, ast.Name):
                return
            local_name = sub.value.id
            if local_name in value_shadowed:
                return
            real_module = module_imports.get(local_name)
            _in_tree_from_import = False
            if real_module is None:
                # WI-gabak: the from-import spelling of the same read.
                # ``from flask import request; request.data`` reads an
                # attribute of the object ``flask.request``, which is what an
                # ``attributes:`` row under ``module: flask.request``
                # describes; reading only ``module_imports`` would emit nothing
                # for the spelling every Flask handler uses, so such a row could
                # never match. A binding of the PROJECT takes the
                # retargets below exactly as ``import pkg.sub as sub`` does
                # (``sub.CONST`` -> ``references``) and, where they place
                # nothing (``Klass.X`` on a from-imported class, a name a
                # generated module defines at import time), emits NOTHING:
                # never a phantom under the project's own prefix (INV-nuzas).
                _binding = imports.get(local_name)
                if _binding is None:
                    return
                real_module = f"{_binding[0]}.{_binding[1]}"
                _in_tree_from_import = _binding_in_tree(
                    _binding[0], _binding[1], global_symbols, resolver,
                )
            # WI-huhum retarget: an in-tree module VARIABLE resolves to its
            # real node. EXACT module match (global_symbols.get) — NOT the
            # suffix-matching _lookup_symbol_by_module — because on this
            # imported-module surface a suffix match would bind an external
            # ``import json as j; j.X`` to a coincidentally-named in-tree
            # ``pkg/json.py`` (an INV-fahub violation; the facade re-export pass
            # in ``analyze_python`` uses exact match for the same reason).
            # ``references`` (not ``module_attr_ref``) keeps this taint-safe:
            # module_attr_ref IS in TAINT_CALL_EDGE_TYPES, so retargeting to a
            # live in-tree node would inject a new taint frontier; references is
            # not, and matches _emit_variable_refs' first-party module-variable
            # read. Scope-shadow-guarded so a param/local rebinding the alias
            # stays phantom.
            if local_name not in local_bindings:
                target = global_symbols.get((real_module, sub.attr))
                # INV-nuzas category A: a non-call read of an in-tree
                # module-level FUNCTION (``import pkg.helpers as h; h.compute``
                # used as a value) resolves to the real function, extending
                # WI-huhum's kind=variable retarget. Same exact-match + shadow
                # guards apply; ``references`` stays taint-safe for functions
                # too (references not in TAINT_CALL_EDGE_TYPES; a call
                # ``h.compute()`` is skipped above and handled by the calls
                # pipeline, so this only fires on function-object reads).
                # It also covers a CLASS read as a value (WI-gabak)
                # (``fields.String`` in a marshalling dict, ``m.Klass`` in an
                # ``isinstance``): a construction is a call and skipped above,
                # so what reaches here is the class OBJECT, and a phantom for a
                # class of the project is the same INV-nuzas shape.
                if target is not None and target.kind in ("variable", "function", "class"):
                    edges.append(Edge.create(
                        src=caller_symbol.id,
                        dst=target.id,
                        edge_type="references",
                        line=sub.lineno,
                        evidence_type="ast_name_read",
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))
                    return
                # INV-nuzas category B (WI-tanot): the attribute names an in-tree
                # SUBMODULE / subpackage of the imported module (``import
                # hypergumbo_core as hc; hc.linkers``), not a variable/function —
                # resolve it to the submodule's first-party file/package node via
                # ``module_to_file_id`` (the map ``_extract_import_edges`` uses)
                # instead of a workspace-prefixed phantom external. EXACT dotted
                # match only (no suffix), and ``references`` (not module_attr_ref)
                # keeps it taint-safe. The shadow guard (local_bindings) already
                # applied above.
                if module_to_file_id is not None:
                    submodule_fid = module_to_file_id.get(
                        f"{real_module}.{sub.attr}"
                    )
                    if submodule_fid is not None:
                        edges.append(Edge.create(
                            src=caller_symbol.id,
                            dst=submodule_fid,
                            edge_type="references",
                            line=sub.lineno,
                            evidence_type="ast_name_read",
                            origin=PASS_ID,
                            origin_run_id=run_id,
                        ))
                        return
            if _in_tree_from_import:
                return
            qname = f"{real_module}.{sub.attr}"
            carrier = attr_carriers.get(id(sub))
            edges.append(Edge.create(
                src=caller_symbol.id,
                dst=f"python:{real_module}:0-0:{qname}:attribute",
                edge_type="module_attr_ref",
                line=sub.lineno,
                evidence_type="module_attribute_reference",
                origin=PASS_ID,
                origin_run_id=run_id,
                meta={"attr_carrier": carrier} if carrier is not None else None,
            ))

        def _walk(nodes: list[ast.AST]) -> None:
            for node in nodes:
                if isinstance(node, scope_boundary):
                    continue  # a nested scope is emitted by its own pass
                if isinstance(node, ast.Attribute):
                    _emit_one(node)
                _walk(list(ast.iter_child_nodes(node)))

        _walk(list(block_nodes))

    # Helper to extract edges from a code block (function body, module level, etc.)
    def _bind_project_class_fields(
        prefix: str,
        cls: "Symbol | None",
        external_var_types: dict[str, str],
        *,
        hop: bool = True,
    ) -> None:
        """Bind ``<prefix>.<field>`` to the module ``cls`` typed that field with.

        ``class_external_field_types[C]`` is filled from ``C.__init__``
        (``self.conn = sqlite3.connect(p)``) and reaches ``self.conn.execute()``
        INSIDE ``C`` through the ``self.<field>`` keys the FunctionDef arm
        writes; a caller holding an instance of ``C`` in a local or parameter
        (``svc = Service(); svc.conn.execute(q)``) needs this binding too, or its
        chain emits the ``external`` placeholder and a catalogued method-kind
        sink stays unmatchable (INV-mumov). Same map, same namespaced key shape, written at the
        BINDING site so a rebinding of ``prefix`` (any of the three typed
        assignment arms, or an external one) replaces the stale paths first --
        which is also why ``cls=None`` is a pure purge.

        One ``hop`` through a project-class field (``app.svc.conn`` when
        ``App.svc`` is a ``Service``) and no further. The repo-wide maps are
        keyed by class-symbol id, so a class defined in another file (the
        common case: ``from svc import Service``) and a same-short-name class
        in two files both resolve exactly; only the single-file fallback
        (``extract_nodes``) keys by bare name, and there a same-name collision
        (``class_name_counts``) is refused the way WI-supat refuses the
        receiver-type id, since the map could be the wrong twin's.
        """
        for stale in [k for k in external_var_types if k.startswith(prefix + ".")]:
            del external_var_types[stale]
        if cls is None:
            return
        if field_maps_by_class_id is not None:
            _proj = field_maps_by_class_id[0].get(cls.id, {})
            _ext = field_maps_by_class_id[1].get(cls.id, {})
        elif class_name_counts.get(cls.name, 0) > 1:
            return
        else:
            _proj = class_field_types.get(cls.name, {})
            _ext = class_external_field_types.get(cls.name, {})
        for _fld, _mod in _ext.items():
            external_var_types[f"{prefix}.{_fld}"] = _mod
        if hop:
            for _fld, _fsym in _proj.items():
                _bind_project_class_fields(
                    f"{prefix}.{_fld}", _fsym, external_var_types, hop=False,
                )

    # WI-sisam: each function's :func:`_receiver_value_bindings`, by caller id,
    # filled as the function loop below reaches the function and read by
    # ``_process_call`` for the calls of its body.
    _receiver_bindings_by_caller: dict[str, dict[str, list[ast.expr] | None]] = {}
    _module_receiver_bindings = (
        _receiver_value_bindings(tree) if isinstance(tree, ast.Module) else None
    )

    def process_code_block(
        block_nodes: list[ast.AST],
        caller_symbol: Symbol,
        var_types: dict[str, Symbol] | None = None,
        stack: ScopeStack | None = None,
        external_var_types: dict[str, str] | None = None,
        assigned_names: "set[str] | None" = None,
    ) -> None:
        """Process AST nodes within a code block, tracking variable types.

        ``stack`` is the caller's materialized LEGB frame chain
        (``None`` at module level). Its immediate frame is the enclosing-function
        inner scope (INV-mofav — nested helpers of ``caller_symbol``, consulted
        before ``local_symbols``); its outer frames add the last-resort
        enclosing-scope lookup for bare calls to grandparent helpers. The type
        inference input (``_resolve_call_target``) sees only the immediate frame.

        ``external_var_types`` (WI-fuvuj) maps a local variable name to the
        catalog module string of the I/O object it was assigned from a known
        constructor (``f = open(p)`` → ``{"f": "file"}``). It parallels
        ``var_types`` (which tracks in-repo class types) and lets
        ``_process_call`` emit a module-qualified unresolved dst for method
        calls on those variables.
        """
        if var_types is None:
            var_types = {}
        if external_var_types is None:
            external_var_types = {}

        # INV-dulum: the names this block's scope binds to a VALUE, nearest
        # binding first. An import (or builtin) meaning is not live for them,
        # so every import-map consumer below reads the scope-narrowed maps.
        _value_shadow = (
            stack.value_shadowed() if stack is not None else frozenset()
        )

        def _external_constructor_module(call: ast.Call) -> str | None:
            """This block's import maps, bound to the module-level resolver --
            with the block's own scope, so a parameter or local that shadows an
            imported name (or a builtin constructor) types nothing."""
            return _external_constructor_type(
                call, imports, module_imports, shadowed=_value_shadow,
            )

        def _bind_external(name: str, ext_type: str, medium: str | None) -> None:
            """Type ``name`` as ``ext_type``, with its library member types and,
            when the producer says, the medium its streams carry (WI-himim)."""
            _bind_project_class_fields(name, None, external_var_types)
            external_var_types[name] = ext_type
            if medium is not None:
                external_var_types[_medium_key(name)] = medium
            for _key, _member_type in load_library_member_types("python").items():
                if _key.startswith(ext_type + "."):
                    _member = f"{name}.{_key[len(ext_type) + 1:]}"
                    external_var_types[_member] = _member_type
                    if medium is not None:
                        external_var_types[_medium_key(_member)] = medium

        def _bind_awaited_producer(targets: list[ast.expr], call: ast.Call) -> None:
            """``x = await f(...)`` / ``a, b = await f(...)`` (WI-himim).

            The plain assignment arms type neither an AWAITED call nor a
            producer's TUPLE target, so without this ``reader, writer = await
            asyncio.open_connection(h, p)`` leaves both untyped and ``reader.read()`` reaches no row. A Name target takes
            the producer's ``signatures`` row through the constructor resolver
            (its binding check included); a Tuple target takes the producer's
            ``tuple_returns`` row position by position.
            """
            qualified = _call_qualified_name(call, imports, module_imports, _value_shadow)
            if qualified is None:
                return
            medium = _STREAM_FACTORY_MEDIA.get(qualified)
            for target in targets:
                if isinstance(target, ast.Tuple):
                    _types = load_library_tuple_returns("python").get(qualified, ())
                    # A target of another arity, or with a starred element
                    # (``a, *rest = ...``), is not typed by position at all.
                    if len(_types) != len(target.elts) or any(
                        isinstance(_elt, ast.Starred) for _elt in target.elts
                    ):
                        continue
                    for _elt, _type in zip(target.elts, _types, strict=True):
                        if isinstance(_elt, ast.Name):
                            _bind_external(_elt.id, _type, medium)
                elif isinstance(target, ast.Name):
                    _type_one = _external_constructor_module(call)
                    if _type_one is not None:
                        _bind_external(target.id, _type_one, medium)

        # The caller method's OWN __init__ field names (WI-hiziz)
        # (from the closure-visible ``class_own_field_names``). The Site-3 emit
        # excludes these so an own field re-declared by the caller's class never
        # resolves against a same-named PARENT field of a different type.
        _own_field_names = (
            class_own_field_names.get(
                caller_symbol.qualified_name.split(".")[-2], frozenset()
            )
            if caller_symbol.kind == "method"
            and "." in (caller_symbol.qualified_name or "")
            else frozenset()
        )
        # WI-gulaz: the Django manager oracle for THIS block, sharing its live
        # ``var_types`` so an instance bound below is a manager root after.
        # ``None`` on a repository with no relation declarations, which keeps
        # the single-file ``extract_nodes`` path and every non-Django tree off
        # the Django-specific paths.
        # Computed ONCE per block and threaded into every recursion below, so a
        # nested level sees the block's bindings rather than an empty set
        # derived from its own one-node slice (INV-hovoj).
        _assigned = (
            assigned_names if assigned_names is not None
            else _assigned_names(block_nodes)
        )
        _oracle: _DjangoReceiverOracle | None = None
        if django_index:
            _oracle = _DjangoReceiverOracle(
                django_index, var_types,
                django_index.class_by_id.get(
                    method_to_enclosing_class_id.get(caller_symbol.id, ""),
                ),
                _resolve_class_name,
                _assigned,
            )
        _manager_root = _oracle.manager_root if _oracle is not None else None
        # WI-kutal: the OWN-body method table of the class ``self`` denotes in
        # this block's caller, for Case 2a -- ``{}`` when it denotes none,
        # which includes module level (no frame binds ``self``).
        _self_class_id = (
            _self_receiver_class_id(
                stack, _func_symbol_by_id, method_to_enclosing_class_id,
            )
            if stack is not None
            else None
        )
        _self_methods = (
            methods_by_class_id.get(_self_class_id, {})
            if _self_class_id is not None
            else {}
        )

        def _emit_orm_evaluation(
            expr: ast.expr,
            dunder: str,
            lineno: int,
            ext_types: dict[str, str],
        ) -> None:
            """WI-fasap: a CALL SITE for the implicit evaluation of a lazy QuerySet.

            A ``for`` over ``Order.objects.filter(...)``, a comprehension, an
            index subscript or ``list(qs)`` is where Django runs the query --
            Python calls ``__iter__`` / ``__aiter__`` / ``__getitem__`` on the
            receiver -- yet none of them is an ``ast.Call`` the walker would
            emit. Without this edge the read has no call site, and the lazy
            combinators would have to stay under ``db_read`` and mint a source
            at a call that reads nothing (measurement 0013). Typed through the ONE receiver predicate
            (``_receiver_type``): a parameter that happens to hold a QuerySet
            is refused exactly as it is for ``.filter()`` by name.

            ``call_construct="protocol"``: the construct is a language protocol
            invoked by syntax, not a spelled method call, and ``taint.py``'s F3
            gate keys on ``"method"`` to mean "an untyped receiver with no
            evidence" -- this edge has evidence, so it must not wear that label.
            """
            hint = _receiver_type(
                expr, ext_types, _external_constructor_module, _manager_root,
            )
            if hint != DJANGO_ORM_MODULE:
                return
            edges.append(_call_stub(
                caller_symbol, dunder, lineno, run_id,
                module=DJANGO_ORM_MODULE, call_construct="protocol",
                meta={
                    "framework_dispatch": "django_orm",
                    "resolution_quality": "type_inferred",
                },
            ))

        for node in block_nodes:
            # INV-ruluv: skip a directly-body-nested def/class. It is processed
            # independently by the ast.walk(tree) loop with its OWN caller_symbol
            # and fresh param_types; recursing into it here would attribute its
            # edges to the enclosing caller under a stale var_types (and
            # double-emit). The top-level entry passes the whole ``node.body``,
            # so such a def/class arrives as a top-level block node the
            # child-descent guard below would never test (mirrors
            # ``_emit_module_attr_refs._walk``'s top-of-loop scope-boundary skip).
            if isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                continue

            # WI-fasap: the iterable of a ``for`` is an EVALUATION of a lazy
            # QuerySet -- the read itself, in the scope that composed the query.
            if isinstance(node, (ast.For, ast.AsyncFor)):
                _emit_orm_evaluation(
                    node.iter,
                    "__aiter__" if isinstance(node, ast.AsyncFor) else "__iter__",
                    node.lineno,
                    external_var_types,
                )

            # INV-ruluv: a comprehension / lambda is its OWN binding scope. Prune
            # ``var_types`` (and, INV-hovoj, ``assigned_names``) of the names it
            # binds before recursing into its scope-internal parts, so a target/param that SHADOWS an outer typed
            # name does not inherit the stale outer type (which would emit a
            # confidently-wrong receiver_type_hint). Pruning at scope ENTRY (per
            # node) — not at the child-descent site — is what keeps a NESTED
            # comprehension's inner target pruned: the inner comp arrives here as
            # a block node (via ``_comprehension_scope_nodes``), not as a child.
            if isinstance(
                node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
            ):
                _shadow = _subscope_bound_names(node)
                _pruned_vt, _pruned_ext = _prune_shadowed(
                    var_types, external_var_types, _shadow
                )
                # WI-safit: the same names extend the LEGB chain for the
                # comprehension's own parts (a no-op today -- comprehension
                # targets already sit in the function's frame -- kept so both
                # subscope kinds take one path).
                _sub_stack = stack.enter_subscope(_shadow) if stack else stack
                # generators[0].iter is eagerly evaluated in the ENCLOSING scope.
                process_code_block(
                    [node.generators[0].iter], caller_symbol, var_types,
                    stack=stack, external_var_types=external_var_types,
                    assigned_names=_assigned,
                )
                # WI-fasap: every generator's iterable is an evaluation -- the
                # first under the enclosing scope's types, the rest under the
                # comprehension's own pruned scope, the same split as the walk.
                for _gi, _gen in enumerate(node.generators):
                    _emit_orm_evaluation(
                        _gen.iter,
                        "__aiter__" if _gen.is_async else "__iter__",
                        node.lineno,
                        external_var_types if _gi == 0 else _pruned_ext,
                    )
                # INV-hovoj: the comprehension's own targets are NEW bindings,
                # not the block's assigned-but-untyped names: ``[label.x for
                # label in events]`` after ``label = d.get(k)`` is a fresh
                # ``label``, so the untyped-root guard must not refuse it.
                for _part in _comprehension_scope_nodes(node):
                    process_code_block(
                        [_part], caller_symbol, _pruned_vt,
                        stack=_sub_stack, external_var_types=_pruned_ext,
                        assigned_names=_assigned - _shadow,
                    )
                continue

            if isinstance(node, ast.Lambda):
                _shadow = _subscope_bound_names(node)
                _pruned_vt, _pruned_ext = _prune_shadowed(
                    var_types, external_var_types, _shadow
                )
                # WI-safit: a lambda parameter is a binding like any other. Its
                # names extend the caller's LEGB frame for the BODY only, so the
                # bare-name builtin / external arms and the import-map consumers
                # all see ``lambda x, len=f: len(x)``'s ``len`` as a local.
                _sub_stack = stack.enter_subscope(_shadow) if stack else stack
                # default / kw_default exprs are evaluated in the ENCLOSING scope.
                for _dflt in (
                    *node.args.defaults,
                    *(d for d in node.args.kw_defaults if d is not None),
                ):
                    process_code_block(
                        [_dflt], caller_symbol, var_types,
                        stack=stack, external_var_types=external_var_types,
                        assigned_names=_assigned,
                    )
                # INV-hovoj: a lambda parameter is a new binding too.
                process_code_block(
                    [node.body], caller_symbol, _pruned_vt,
                    stack=_sub_stack, external_var_types=_pruned_ext,
                    assigned_names=_assigned - _shadow,
                )
                continue

            # Track variable assignments for type inference
            # e.g., stub = EmailServiceStub(channel) -> var_types['stub'] = EmailServiceStub
            # An annotated assignment whose annotation is a typing special form
            # (``R: Final = Registry()``, ``x: Any = f()``) is typed from its VALUE,
            # exactly as the same assignment without the annotation: the special
            # form names no type (WI-pizan-botiz). Every other annotated assignment
            # is typed by its annotation below.
            assign = (
                node if isinstance(node, ast.Assign)
                else _special_form_assign_view(node, imports, module_imports)
            )
            if assign is not None:
                # WI-himim: a rebinding drops the medium the old value carried
                # (and its members'), whatever the new value is.
                for _bound_name in _assigned_simple_names(assign.targets):
                    for _stale in [
                        k for k in external_var_types
                        if (k == _bound_name or k.startswith(_bound_name + "."))
                        and k.endswith(_MEDIUM_SEGMENT)
                    ]:
                        del external_var_types[_stale]
                if isinstance(assign.value, ast.Await) and isinstance(assign.value.value, ast.Call):
                    _bind_awaited_producer(assign.targets, assign.value.value)
                # WI-gulaz: a MODEL INSTANCE returned by a manager --
                # ``o = Order.objects.get(...)``, ``p = order.payments.create(...)``,
                # ``obj, made = ....get_or_create(...)`` -- binds the target to the
                # project class the way a constructor does, so its accessors are
                # manager roots below. Before the generic Call branch, which
                # cannot resolve a chained callee and would leave the name untyped.
                if _oracle is not None and isinstance(assign.value, ast.Call):
                    for target in assign.targets:
                        _bound = (
                            target if isinstance(target, ast.Name)
                            else target.elts[0]
                            if isinstance(target, ast.Tuple) and target.elts
                            and isinstance(target.elts[0], ast.Name)
                            else None
                        )
                        if _bound is None:
                            continue
                        _model = _oracle.instance_from_call(
                            assign.value, unpacked=isinstance(target, ast.Tuple),
                        )
                        if _model is not None:
                            var_types[_bound.id] = _model
                            external_var_types.pop(_bound.id, None)
                            _bind_project_class_fields(
                                _bound.id, _model, external_var_types,
                            )
                for target in assign.targets:
                    if isinstance(target, ast.Name) and not isinstance(
                        assign.value, ast.Call,
                    ):
                        # A derivation whose RHS is not a call at all — ``p = d / "f"``.
                        # The Call branch below runs in-repo class resolution first and
                        # only then asks about external types; an operator has no call
                        # target to resolve, so it needs its own entry point rather than
                        # loosening that branch's guard.
                        derived = _derived_receiver_module(
                            assign.value, external_var_types,
                            _external_constructor_module, _manager_root,
                        )
                        if derived is not None:
                            _bind_project_class_fields(target.id, None, external_var_types)
                            external_var_types[target.id] = derived
                    if isinstance(target, ast.Name) and isinstance(assign.value, ast.Call):
                        assigned_class = _resolve_call_target(
                            assign.value, local_symbols,
                            _scope_live(imports, _value_shadow), global_symbols,
                            _scope_live(module_imports, _value_shadow), call_resolver,
                            inner_scope=_frame_defs(stack),
                            sym_by_path_name=_sym_by_path_name,
                            var_types=var_types,
                            shadowed=_value_shadow | (
                                stack.frames[-1].local_names
                                if stack is not None and stack.frames
                                else frozenset()
                            ),
                        )
                        if assigned_class and assigned_class.kind == "class":
                            var_types[target.id] = assigned_class
                            _bind_project_class_fields(
                                target.id, assigned_class, external_var_types,
                            )
                        elif assigned_class and assigned_class.kind in ("function", "method"):
                            # Return type inference: if the function has a
                            # return type annotation pointing to a class,
                            # track the variable's type from that annotation.
                            ret_class = _returned_class(
                                assigned_class, local_symbols, imports,
                                global_symbols, call_resolver, _sym_by_path_name,
                                imports_by_path,
                            )
                            if ret_class:
                                var_types[target.id] = ret_class
                                _bind_project_class_fields(
                                    target.id, ret_class, external_var_types,
                                )
                        elif assigned_class is None:
                            # WI-fuvuj: in-repo resolution found no class. If
                            # the RHS is a known I/O constructor (open(...),
                            # socket.socket()), record the inferred receiver
                            # type so method calls on this variable emit a
                            # module-qualified unresolved dst.
                            ext_module = _external_constructor_module(assign.value)
                            if ext_module is None:
                                # A derivation from an already-typed receiver is itself
                                # typed (``p = d / "f"``). Constructor first: that answers
                                # "does this BUILD a catalogued object", which is a
                                # different question from "does this PRESERVE a type".
                                ext_module = _derived_receiver_module(
                                    assign.value, external_var_types,
                                    _external_constructor_module, _manager_root,
                                )
                            if ext_module is not None:
                                _bind_project_class_fields(target.id, None, external_var_types)
                                external_var_types[target.id] = ext_module

            # An ANNOTATED assignment (``d: Path = raw``) types its target exactly
            # the way an annotated parameter does (WI-zilag); it matters because an
            # AnnAssign root seeds a whole derivation chain. Same binding-checked resolver as
            # every other bare-name inference here, so the FP classes it refuses
            # (a same-named class from another library, an in-file class) are refused
            # at this entry point too.
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                ann_hint = _annotation_module_hint(node.annotation)
                if ann_hint is not None:
                    _bind_project_class_fields(node.target.id, None, external_var_types)
                    external_var_types[node.target.id] = ann_hint

            # Function reference in assignment RHS: callback = my_func
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
                _emit_function_ref(node.value, caller_symbol, stack=stack)

            # WI-fuvuj: ``with open(p) as f:`` / ``with socket.socket() as s:``
            # — the dominant I/O constructor idiom. Type the bound name from
            # the context-manager constructor so method calls inside the body
            # emit a module-qualified unresolved dst. The body is still
            # recursed below (the generic ast.iter_child_nodes traversal).
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if (
                        isinstance(item.optional_vars, ast.Name)
                        and isinstance(item.context_expr, ast.Call)
                    ):
                        ext_module = _external_constructor_module(item.context_expr)
                        if ext_module is None:
                            # WI-tumol: a context manager DERIVED from a typed
                            # receiver -- ``with opener.open(url) as resp:``,
                            # the idiom django's TemplateCommand.download uses
                            # -- types the name the same way the assignment
                            # branch types ``resp = opener.open(url)``:
                            # constructor first, then the signature-row
                            # derivation. ``__enter__`` is taken to return the
                            # object itself, the assumption the constructor
                            # form above already makes.
                            ext_module = _derived_receiver_module(
                                item.context_expr, external_var_types,
                                _external_constructor_module, _manager_root,
                            )
                        if ext_module is not None:
                            external_var_types[item.optional_vars.id] = ext_module

            # Process calls
            if isinstance(node, ast.Call):
                _edges_before_call = len(edges)
                _process_call(
                    node, caller_symbol, local_symbols, imports, global_symbols,
                    module_imports, var_types, edges, call_resolver,
                    sym_by_path_name=_sym_by_path_name,
                    imports_by_path=imports_by_path,
                    run_id=run_id,
                    stack=stack,
                    external_var_types=external_var_types,
                    function_aliases=function_aliases,
                    local_aliases=local_aliases_by_caller.get(caller_symbol.id),
                    own_field_names=_own_field_names,
                    method_to_enclosing_class_id=method_to_enclosing_class_id,
                    self_methods=_self_methods,
                    class_name_counts=class_name_counts,
                    django_oracle=_oracle,
                    receiver_bindings=_receiver_bindings_by_caller.get(
                        caller_symbol.id,
                    ),
                    module_receiver_bindings=_module_receiver_bindings,
                )
                _stamp_io_mode(edges, _edges_before_call, node)
                # WI-fasap: ``list(qs)`` and its peers evaluate the QuerySet.
                # The name must still BE the builtin: an import or a binding in
                # any enclosing frame refuses it (INV-kipor, the same guard the
                # bare-builtin arm of ``_process_call`` spells out).
                if (
                    isinstance(node.func, ast.Name)
                    and node.func.id in DJANGO_ORM_EVALUATING_BUILTINS
                    and node.args
                    and node.func.id not in imports
                    and node.func.id not in (
                        frozenset().union(*(f.local_names for f in stack.frames))
                        if stack is not None and stack.frames
                        else frozenset()
                    )
                ):
                    _emit_orm_evaluation(
                        node.args[0], "__iter__", node.lineno, external_var_types,
                    )
                # Function references in call arguments: map(transform, items)
                for arg in node.args:
                    if isinstance(arg, ast.Name):
                        _emit_function_ref(arg, caller_symbol, stack=stack)
                for kw in node.keywords:
                    if isinstance(kw.value, ast.Name):
                        _emit_function_ref(kw.value, caller_symbol, stack=stack)

            # WI-gubar: a @property attribute READ (obj.prop) is an
            # ast.Attribute in Load context, NOT an ast.Call, so the calls
            # pipeline never sees it and the getter (Symbol.end_line,
            # ValidationResult.ok) looks dead. Emit an unresolved `calls` edge
            # carrying receiver_type_hint — mirroring the method-call hint
            # producer in _process_call (WI-noham) — and let the inherited_calls
            # linker mint the resolved edge (its strict Site-2 lookup finds the
            # getter, kind 'method', on the concrete type). Gated on a
            # var_types-typed INSTANCE receiver whose target attribute is a
            # @property getter; a bare-CLASS receiver (ClassName.prop yields the
            # descriptor, not the value) is deliberately excluded, so no
            # INV-fahub scope guard is needed (var_types is per-function
            # scope-local, unlike the file-global local_symbols the bare-class
            # hint branch in _process_call consults).
            # call_construct='method' keeps the unresolved edge taint-safe.
            # Restricted to function/method callers: at MODULE scope
            # caller_symbol is the <module> pseudo-node (kind='file'), and a
            # file-kind src emitting a `calls` edge would introduce a NEW
            # runtime_coherence offender in the (file, python, external_symbol,
            # python) partition — which already carries `imports` — breaking the
            # ADR-0023 §3 shrink-only ratchet (module-level property reads are
            # rare, so the restriction costs little).
            if (
                caller_symbol.kind in ("function", "method")
                and isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and isinstance(node.value, ast.Name)
                and node.value.id in var_types
                and id(node) not in _call_func_attr_ids
            ):
                _getter = _resolve_property_getter(
                    var_types[node.value.id], node.attr,
                    local_symbols, _sym_by_path_name,
                    property_getter_by_path_name,
                )
                if _getter is not None and not _import_shadowed(
                    var_types[node.value.id], imports, module_imports, local_symbols,
                ):
                    _prop_recv = var_types[node.value.id]
                    _prop_meta: dict[str, str] = {
                        "resolution_quality": "type_inferred",
                    }
                    # WI-supat: stamp the concrete receiver-type id only when
                    # trustworthy (file-unique short name AND not import-shadowed),
                    # as in the method-call Site-2 producer. class_name_counts /
                    # imports / module_imports are closure-visible from
                    # _extract_edges.
                    if _receiver_type_id_trustworthy(
                        _prop_recv, class_name_counts, imports, module_imports,
                        local_symbols,
                    ):
                        _prop_meta["receiver_type_id"] = _prop_recv.id
                    edges.append(_call_stub(
                        caller_symbol, node.attr, node.lineno, run_id,
                        call_construct="method",
                        receiver_type_hint=_prop_recv.name, meta=_prop_meta,
                    ))

            # Function references in dict values: {"GET": handle_get}
            if isinstance(node, ast.Dict):
                for val in node.values:
                    if isinstance(val, ast.Name):
                        _emit_function_ref(val, caller_symbol, stack=stack)

            # Function references in list/tuple: [func_a, func_b]
            if isinstance(node, (ast.List, ast.Tuple)):
                for elt in node.elts:
                    if isinstance(elt, ast.Name):
                        _emit_function_ref(elt, caller_symbol, stack=stack)

            # WI-fasap: an INDEX subscript evaluates the QuerySet (``qs[0]``);
            # a SLICE composes another one and is handled as a derivation in
            # ``_derived_receiver_module`` instead.
            if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
                _emit_orm_evaluation(
                    node.value, "__getitem__", node.lineno, external_var_types,
                )

            # Recurse into child nodes (but not into nested function defs —
            # those get their own caller_symbol in the outer FunctionDef loop).
            for child in ast.iter_child_nodes(node):
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    process_code_block(
                        [child], caller_symbol, var_types,
                        stack=stack,
                        external_var_types=external_var_types,
                        assigned_names=_assigned,
                    )

    (
        _extract_param_types,
        _annotation_module_hint,
        _extract_external_param_types,
    ) = _make_param_type_helpers(
        local_symbols, imports, global_symbols, module_imports, call_resolver,
        interprocedural_param_types,
    )

    def _resolve_decorator_target(
        decorator: ast.expr,
        owner_class: str | None = None,
    ) -> Symbol | None:
        """Resolve the target of a decorator expression to a Symbol.

        Handles:
        - @decorator -> decorator function
        - @decorator(args) -> decorator function
        - @module.decorator -> module.decorator function
        - @app.get("/path") -> app.get method
        """
        # For Call decorators, extract the actual function being called
        # @decorator(args) or @app.get("/path")
        if isinstance(decorator, ast.Call):
            decorator = decorator.func

        # Simple name: @decorator or @dataclass
        if isinstance(decorator, ast.Name):
            name = decorator.id
            # WI-barip: a decorator defined earlier in the SAME class body
            # (``def deco(f)`` then ``@deco``) is reached: the class body's
            # namespace is live while it executes. Methods are keyed by
            # their class's chain, so it is asked for as ``Class.deco`` first.
            symbol = (
                local_symbols.get(f"{owner_class}.{name}") if owner_class else None
            ) or local_symbols.get(name)
            if symbol:
                return symbol
            # Check imports (with suffix matching)
            if name in imports:
                module_name, original_name = imports[name]
                return _lookup_symbol_by_module(
                    global_symbols, module_name, original_name, resolver=resolver
                )

        # Attribute: @module.decorator or @app.get
        elif isinstance(decorator, ast.Attribute):
            if isinstance(decorator.value, ast.Name):
                receiver_name = decorator.value.id
                attr_name = decorator.attr

                # Check if receiver is a local class (e.g., @Registry.register):
                # the member of that class's own body (WI-barip).
                receiver = local_symbols.get(receiver_name)
                if receiver is not None and receiver.kind == "class":
                    symbol = _class_member(receiver, attr_name, local_symbols)
                    if symbol:
                        return symbol

                # Check if receiver is an imported module (with suffix matching)
                if receiver_name in module_imports:
                    module_name = module_imports[receiver_name]
                    return _lookup_symbol_by_module(
                        global_symbols, module_name, attr_name, resolver=resolver
                    )

        return None

    def _process_decorators(
        decorated_symbol: Symbol,
        decorator_list: list[ast.expr],
    ) -> None:
        """Create decorated_by edges for each decorator on a symbol."""
        for decorator in decorator_list:
            decorator_symbol = _resolve_decorator_target(
                decorator,
                # The owning class's registry key (``A.B`` for a method of a
                # nested class), the prefix its body's defs are keyed under.
                (decorated_symbol.qualified_name or decorated_symbol.name)
                .rsplit(".", 1)[0]
                if decorated_symbol.kind == "method" else None,
            )

            # Get the line number from the decorator itself
            line = getattr(decorator, "lineno", 0)

            if decorator_symbol:
                edges.append(Edge.create(
                    src=decorated_symbol.id,
                    dst=decorator_symbol.id,
                    edge_type="decorated_by",
                    line=line,
                    evidence_type="ast_decorator",
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))
            else:
                # Emit unresolved edge for decorators we can't resolve
                # This helps track framework decorators like @app.get
                if isinstance(decorator, ast.Call):
                    dec_func = decorator.func
                else:
                    dec_func = decorator

                if isinstance(dec_func, ast.Attribute) and isinstance(
                    dec_func.value, ast.Name
                ):
                    receiver_name = dec_func.value.id
                    attr_name = dec_func.attr
                    dst_id = f"python:unresolved:0-0:{receiver_name}.{attr_name}:unresolved"
                    edges.append(Edge.create(
                        src=decorated_symbol.id,
                        dst=dst_id,
                        edge_type="decorated_by",
                        line=line,
                        evidence_type="ast_decorator",
                        is_resolved=False,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))

            # Check for Django signal receiver decorator: @receiver(signal, ...)
            # Creates dispatches_to edges (meta framework_dispatch
            # ``django_signal``) from signal to handler
            _process_signal_receiver(decorated_symbol, decorator, line)

    def _process_signal_receiver(
        decorated_symbol: Symbol,
        decorator: ast.expr,
        line: int,
    ) -> None:
        """Create ``dispatches_to`` edges for Django @receiver decorators.

        When a function is decorated with @receiver(signal) or @receiver([sig1, sig2]),
        create a ``dispatches_to`` edge (evidence_type ``ast_decorator``, meta
        framework_dispatch ``django_signal``) from each signal to the decorated
        function.
        """
        # Must be a call: @receiver(signal, ...)
        if not isinstance(decorator, ast.Call):
            return

        # Check if decorator is "receiver"
        dec_func = decorator.func
        decorator_name = None
        if isinstance(dec_func, ast.Name):
            decorator_name = dec_func.id
        elif isinstance(dec_func, ast.Attribute):
            decorator_name = dec_func.attr

        if decorator_name != "receiver":
            return

        # Extract signals from first argument
        if not decorator.args:
            return

        first_arg = decorator.args[0]
        signal_nodes: list[ast.expr] = []

        # Handle @receiver([signal1, signal2])
        if isinstance(first_arg, ast.List):
            signal_nodes = first_arg.elts
        else:
            # Single signal: @receiver(post_save)
            signal_nodes = [first_arg]

        # Create a dispatches_to edge for each signal
        for signal_node in signal_nodes:
            signal_symbol = None

            if isinstance(signal_node, ast.Name):
                signal_name = signal_node.id
                signal_symbol = local_symbols.get(signal_name)
                if not signal_symbol and signal_name in imports:
                    module_name, original_name = imports[signal_name]
                    signal_symbol = _lookup_symbol_by_module(
                        global_symbols, module_name, original_name, resolver=resolver
                    )

            if signal_symbol:
                edges.append(Edge.create(
                    src=signal_symbol.id,
                    dst=decorated_symbol.id,
                    edge_type="dispatches_to",
                    line=line,
                    evidence_type="ast_decorator",
                    meta={"framework_dispatch": "django_signal"},
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))
            elif isinstance(signal_node, ast.Name):
                # Unresolved signal - emit edge anyway for visibility
                dst_id = make_symbol_id(
                    "python", "unresolved", 0, 0, signal_node.id, "signal",
                )
                edges.append(Edge.create(
                    src=dst_id,
                    dst=decorated_symbol.id,
                    edge_type="dispatches_to",
                    line=line,
                    evidence_type="ast_decorator",
                    is_resolved=False,
                    meta={"framework_dispatch": "django_signal"},
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

    # Pre-collect class field types for self.field.method() resolution (INV-014).
    # Scans __init__ methods for self.field = param (typed) and self.field = Class()
    # assignments, building a per-class map of field name -> type Symbol.
    if class_maps is None:
        class_maps = _collect_class_field_maps(
            tree, local_symbols, imports, global_symbols, module_imports,
            call_resolver, class_name_counts, interprocedural_param_types,
            class_symbol_by_node_id=class_symbol_by_node_id,
        )
    class_field_types, class_own_field_names, class_external_field_types = class_maps

    # WI-gulot: resolve module-level function aliases (`f = g` where g is a
    # function/method, incl. an imported g). The LHS is extracted as a
    # kind=variable node, so a call through the alias otherwise dead-ends at a
    # 0-out-degree variable and the target appears uncalled (INV-pohik). This name->target map is consumed by _process_call to
    # resolve an alias call straight to the real body (so callers reach it and
    # the target is genuinely `calls`-reachable).
    # Scan MODULE-LEVEL statements only (``tree.body``), NOT ``ast.walk`` — a
    # function-local ``f = g`` must not pollute this module-scope map, else a
    # module variable of the same name would wrongly resolve to g (the LHS name
    # alone can't distinguish the two scopes). The call resolver's own
    # ``kind == "variable"`` guard means non-variable entries here are inert.
    function_aliases: dict[str, Symbol] = {}
    for _al_node in tree.body:
        if not (isinstance(_al_node, ast.Assign) and isinstance(_al_node.value, ast.Name)):
            continue
        _rhs_name = _al_node.value.id
        _alias_target = local_symbols.get(_rhs_name)
        if _alias_target is None and _rhs_name in imports:
            _mod, _orig = imports[_rhs_name]
            _alias_target = _lookup_symbol_by_module(
                global_symbols, _mod, _orig, resolver=call_resolver
            )
        if _alias_target is None or _alias_target.kind not in ("function", "method"):
            continue
        for _al_tgt in _al_node.targets:
            if isinstance(_al_tgt, ast.Name):
                function_aliases[_al_tgt.id] = _alias_target
    # WI-riloj: the function-local twin, per caller id (``h = g; h()`` inside
    # a body, ``_function_local_aliases``); filled as each function is walked.
    local_aliases_by_caller: dict[str, dict[str, Symbol]] = {}

    def _local_alias_target(rhs: str, stack: ScopeStack) -> Symbol | None:
        """What a bare *rhs* read in the caller's body names, for an alias:
        a def in its function scopes, else (unless a local value hides it)
        the module's function, its module alias, or the imported function."""
        found = _frame_defs(stack).get(rhs)
        if found is not None or rhs in stack.value_shadowed():
            return found
        found = function_aliases.get(rhs) or local_symbols.get(rhs)
        if found is None and rhs in imports:
            found = _lookup_symbol_by_module(
                global_symbols, *imports[rhs], resolver=call_resolver,
            )
        return found

    # WI-gubar: whole-tree set of Attribute-node ids that are a call
    # callee, so the @property-read producer inside process_code_block skips
    # them (a method-call callee is handled by _process_call, not a read). ids
    # are unique per-parse, so one whole-tree set covers every function body
    # AND the module-level block, despite process_code_block recursing per-node.
    _call_func_attr_ids = _collect_call_func_attr_ids([tree])

    # WI-muzav-nugak: each class's innermost enclosing FUNCTION node, passing
    # through enclosing classes (Python resolves a class body's free names in
    # the nearest function scope, never in an outer class body).
    _class_enclosing_fn = _class_enclosing_functions(tree)

    def _process_class_body(node: ast.ClassDef, class_symbol: Symbol) -> None:
        """Walk a class body's own statements under the class (WI-muzav-nugak).

        The statements of a class body run when the class is defined, and a
        call there -- ``f = models.CharField(...)``, ``requests.get(...)`` --
        is in no other walked block: module code skips every ClassDef, and each
        method is walked under the method. Without this walk such a call emits
        no calls edge (breaking INV-foluz: every parsed call site emits one),
        and verify-claims reads a class-body flow as a clean all-clear.

        The block is processed like module code, under the class's own symbol
        (the innermost class, as Java's static initializer is anchored,
        INV-bamij). Its ``def`` and ``class`` statements are excluded: they are
        walked under their own symbols. The scope is the enclosing function's
        LEGB chain, if any, plus one frame for the class body's own bindings.
        """
        body: list[ast.AST] = [
            stmt for stmt in node.body
            if not isinstance(
                stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
            )
        ]
        if not body:
            return
        found = _collect_bound_names(body)
        frames: list[Scope] = []
        shadow = frozenset(found.bound)
        fn_node = _class_enclosing_fn.get(id(node))
        fn_symbol = (
            func_symbol_by_node_id.get(id(fn_node)) if fn_node is not None else None
        )
        if fn_symbol is not None:
            frames = _build_scope_stack(
                fn_symbol.id, enclosing_func_id, frame_defs_by_func_id,
                local_names_by_func_id, _value_names_by_func_id,
            ).frames
            shadow |= (
                local_names_by_func_id.get(fn_symbol.id, frozenset())
                | _stmt_shadow_by_func_id.get(fn_symbol.id, frozenset())
                | _enclosing_shadow(fn_symbol.id)
            )
        stack = ScopeStack(frames=[*frames, Scope(
            owner_id=class_symbol.id,
            # The body's own nested classes: a statement of the body reaches
            # them by bare name (``b = B()`` beside ``class B``), which no
            # function inside the class does.
            bindings={
                _name: NestedDef(_member)
                for _name, _member in methods_by_class_id.get(
                    class_symbol.id, {},
                ).items()
                if _member.kind == "class"
            },
            local_names=frozenset(found.bound - found.nonlocals),
            value_names=frozenset(
                (found.stored | _collect_statement_binding_names(list(node.body)))
                - found.imported - found.nonlocals
            ),
        )])
        _emit_module_attr_refs(
            body, class_symbol, local_bindings=shadow,
            value_shadowed=stack.value_shadowed(),
        )
        process_code_block(body, class_symbol, stack=stack)
        _emit_variable_refs(body, class_symbol, local_bindings=shadow)

    # Process functions (including async functions)
    _own_imports = own_imports_by_func_id or {}

    def _read_imports_as(tables: _ImportTables) -> None:
        """Make ``imports`` / ``module_imports`` hold ``tables``."""
        imports.clear()
        imports.update(tables[0])
        module_imports.clear()
        module_imports.update(tables[1])

    _in_function_view = False

    def _import_chain(caller_id: str) -> list[_ImportTables]:
        """The own imports of ``caller_id`` and the functions around it,
        outermost first."""
        chain: list[_ImportTables] = []
        cur: str | None = caller_id
        while cur is not None:
            if cur in _own_imports:
                chain.append(_own_imports[cur])
            cur = enclosing_func_id.get(cur)
        chain.reverse()
        return chain

    for node in walk_module(tree):
        # The file's tables, unless the branch below enters a function that
        # (or whose enclosing function) imports for itself.
        if _in_function_view:
            _read_imports_as(_file_import_tables)
            _in_function_view = False
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Every FunctionDef / AsyncFunctionDef walked here is registered in
            # func_symbol_by_node_id — plain functions (top-level and nested)
            # and methods alike, at symbol extraction (INV-mofav, WI-jafat) — so
            # the node-id lookup is authoritative. The bare-name fallback below
            # is a defensive backstop for any future node reaching this loop
            # unregistered, unreachable on the current producer, mirroring the
            # func_symbol_by_node_id-None backstop above.
            caller_symbol = func_symbol_by_node_id.get(id(node))
            if caller_symbol is None:  # pragma: no cover - WI-jafat: all FunctionDefs are node-id-registered
                caller_symbol = local_symbols.get(node.name)
            if caller_symbol:
                # Process decorators on the function
                _process_decorators(caller_symbol, node.decorator_list)
                _chain = _import_chain(caller_symbol.id)
                if _chain:
                    _read_imports_as(_function_import_tables(_file_import_tables, _chain))
                    _in_function_view = True
                # Extract types from parameter annotations
                param_types = _extract_param_types(node)
                # INV-mumov: the DECLARED parameters, captured before the
                # class-field merge below adds its ``self.<field>`` keys -- a
                # field path is bound only under a name the code can actually
                # write.
                _declared_params = dict(param_types)
                # Merge class field types for self.field.method() resolution,
                # keyed ``self.<field>`` (WI-bufud / INV-hovoj). A field and a
                # local of the same name are different variables; under a BARE
                # key a later ``conn = Other()`` would retype ``self.conn`` (a
                # wrong ``Other.ping`` edge), a comprehension or lambda binding
                # ``conn`` would prune it (the call lost), and a bare
                # ``conn.ping()`` the method never bound would resolve to the
                # field's class. The external map below keys fields the same way.
                if caller_symbol.kind == "method":
                    class_name = caller_symbol.name.split(".")[0]
                    for fname, fsym in class_field_types.get(class_name, {}).items():
                        param_types[f"self.{fname}"] = fsym
                # INV-mofav: each function's inner_scope contains its nested
                # function helpers, keyed by short name. The RAW dict is kept for
                # closure-factory dispatch (which must see only the caller's OWN
                # inner closures, never a grandparent's); call/reference
                # resolution uses the materialized LEGB stack.
                inner_scope = nested_by_parent_id.get(caller_symbol.id)
                stack = _build_scope_stack(
                    caller_symbol.id, enclosing_func_id, frame_defs_by_func_id,
                    local_names_by_func_id, _value_names_by_func_id,
                )
                _emit_closure_factory_dispatch(node, caller_symbol, inner_scope)
                local_aliases_by_caller[caller_symbol.id] = _function_local_aliases(
                    node, functools.partial(_local_alias_target, stack=stack),
                )
                # WI-luhah: add the enclosing-scope binding union so a
                # closure-captured enclosing param/local shadowing a module alias
                # suppresses the (otherwise confidently-wrong) retarget.
                _enclosing = _enclosing_shadow(caller_symbol.id)
                _emit_module_attr_refs(
                    node.body, caller_symbol,
                    local_bindings=_collect_local_bindings(
                        node, include_import_aliases=False
                    ) | _enclosing,
                    value_shadowed=stack.value_shadowed(),
                )
                _ext_var_types = _extract_external_param_types(
                    node, param_types, caller_symbol,
                )
                # The external field types (INV-fibis), keyed NAMESPACED
                # ``self.<field>`` exactly as the ``class_field_types`` ->
                # ``param_types`` merge above keys the in-repo ones.
                # ``external_var_types`` is mutated as the body is walked, so
                # under a bare key a LOCAL of the same name assigned later in
                # the body would overwrite the field's type and thereafter
                # answer for the field. A field and a local of the same name
                # are different variables; namespacing makes them structurally
                # unable to collide instead of relying on statement order.
                if caller_symbol.kind == "method":
                    _own_cls = caller_symbol.name.split(".")[0]
                    for _fld, _mod in class_external_field_types.get(
                        _own_cls, {},
                    ).items():
                        _ext_var_types.setdefault(f"self.{_fld}", _mod)
                    # INV-mumov: one hop further -- ``self.svc.conn`` when the
                    # own field ``svc`` is itself a project class.
                    for _fld, _fsym in class_field_types.get(_own_cls, {}).items():
                        _bind_project_class_fields(
                            f"self.{_fld}", _fsym, _ext_var_types, hop=False,
                        )
                # INV-mumov: an annotated parameter of a project class carries
                # that class's typed fields under the parameter's name.
                for _pname, _pcls in _declared_params.items():
                    _bind_project_class_fields(_pname, _pcls, _ext_var_types)
                _receiver_bindings_by_caller[caller_symbol.id] = (
                    _receiver_value_bindings(node)
                )
                process_code_block(
                    node.body, caller_symbol, param_types, stack=stack,
                    external_var_types=_ext_var_types,
                )
                _emit_variable_refs(
                    node.body, caller_symbol,
                    local_bindings=_collect_local_bindings(node) | _enclosing,
                )

        # Process class decorators and the class body's own statements
        elif isinstance(node, ast.ClassDef):
            class_symbol = class_symbol_by_node_id.get(id(node))
            if class_symbol:
                _process_decorators(class_symbol, node.decorator_list)
                _process_class_body(node, class_symbol)

    # ``ast.walk`` visits a function's ``arguments`` after the function, and
    # the walk's next node restores the file's view, so the walk never ends in
    # a function's view.
    if _in_function_view:  # pragma: no cover - defensive
        _read_imports_as(_file_import_tables)
    # Process module-level code for <module> pseudo-nodes
    module_symbol = local_symbols.get("<module>")
    if module_symbol:
        # Get top-level statements (excluding function/class defs)
        module_level_nodes = [
            node for node in tree.body
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        # WI-luhah: guard the module-scope retarget with the module-level
        # reassignment set so a module-level `import config as cfg; cfg = ...`
        # rebind suppresses the (otherwise confidently-wrong) `cfg.attr` retarget.
        _emit_module_attr_refs(
            module_level_nodes, module_symbol,
            local_bindings=_collect_module_rebound_names(tree),
        )
        # A single module frame with EMPTY bindings: behaviorally identical to
        # stack=None for every resolution surface (immediate/enclosing lookups
        # return None), but its local_names carry the module-scope rebound names
        # so the WI-noham receiver_type_hint local-class guard also fires at
        # module scope (a module-level `X = f(); X.m()` shadowing class `X`).
        module_stack = ScopeStack(frames=[Scope(
            owner_id=module_symbol.id,
            bindings={},
            local_names=_collect_module_local_names(tree),
        )])
        # Module-level code's own scope is the module (WI-sisam).
        if _module_receiver_bindings is not None:
            _receiver_bindings_by_caller[module_symbol.id] = _module_receiver_bindings
        process_code_block(module_level_nodes, module_symbol, stack=module_stack)
        # WI-luhah (references sibling): a module-level import that rebinds
        # a same-named module VARIABLE shadows the bare-name read, so it must not
        # resolve to the variable.
        _emit_variable_refs(
            module_level_nodes, module_symbol,
            local_bindings=_collect_module_import_aliases(tree),
        )

    return edges


def _collect_scope_local_names(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> frozenset[str]:
    """Names bound as a param / assignment / import / ``global`` in *func_node*'s
    OWN body (nested function/class bodies excluded), minus ``nonlocal`` names.

    Feeds ``Scope.local_names`` so the scope-stack enclosing lookup honors LEGB
    local shadowing: a name in this set shadows any same-named
    def in a further-out scope (Python calls the local/global, not the enclosing
    def). ``def``/``class`` statement names are excluded — those are the
    ``NestedDef`` bindings the lookup resolves to directly. Distinct from the
    nested ``_collect_local_bindings`` (variable-reference shadow suppression,
    which does not treat ``global``/``nonlocal``).
    """
    names: set[str] = set()
    for arg in (
        func_node.args.args
        + func_node.args.posonlyargs
        + func_node.args.kwonlyargs
    ):
        names.add(arg.arg)
    if func_node.args.vararg:
        names.add(func_node.args.vararg.arg)
    if func_node.args.kwarg:
        names.add(func_node.args.kwarg.arg)
    found = _collect_bound_names(list(ast.iter_child_nodes(func_node)))
    names |= found.bound
    return frozenset(names - found.nonlocals)


def _collect_scope_value_names(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    statement_names: frozenset[str] | None = None,
) -> frozenset[str]:
    """INV-dulum: the names *func_node*'s OWN scope binds to a VALUE.

    Params, assignment / for / with / walrus targets, and the statement-bound
    forms (``def`` / ``class`` / ``except ... as``, from
    :func:`_collect_statement_binding_names`; pass them as *statement_names*
    when the caller already has them) -- minus every name the scope ALSO binds
    by an ``import``, minus ``nonlocal`` names. Feeds ``Scope.value_names``,
    which :meth:`ScopeStack.value_shadowed` reads to decide where an import or
    builtin meaning is not live.

    WHY NOT ``_collect_scope_local_names``. That set folds imports in with
    assignments, correctly for def-shadowing. Here a local ``import socket``
    binds ``socket`` TO THE MODULE, so treating it as a shadow would withhold
    the type on the ordinary lazy-import idiom -- trading INV-dulum's false
    positive for a false negative. Keep the two apart; they answer different
    questions.

    WHY AN IMPORT WINS WITHIN ITS FRAME. ``try: import socket / except
    ImportError: socket = None`` binds both forms, and the import is the only
    binding a ``socket.socket(...)`` call can actually go through (``None`` has
    no attributes). A ``global`` declaration alone is not a value either: the
    name then means the module-level binding, which is the import.
    """
    found = _collect_bound_names(list(ast.iter_child_nodes(func_node)))
    if statement_names is None:
        statement_names = _collect_statement_binding_names(
            list(ast.iter_child_nodes(func_node)),
        )
    values = _arg_names(func_node.args) | found.stored | statement_names
    return frozenset(values - found.imported - found.nonlocals)


_MapValue = TypeVar("_MapValue")


def _scope_live(
    mapping: dict[str, _MapValue], shadowed: frozenset[str],
) -> dict[str, _MapValue]:
    """An import map as seen from one scope (INV-dulum).

    ``imports`` and ``module_imports`` hold the file's tables, plus the own
    imports of the current function and the functions around it while the
    edge pass walks a function (``_function_import_tables``); they do not
    know which names a scope's parameters and locals shadow. Narrowing them
    by the scope's value-shadowed names here, once, is what makes every
    consumer downstream honor the scope without each one
    growing its own guard -- a per-consumer guard gets applied to one consumer
    and missed on the others (history: WI-hotug). The original map is
    returned, uncopied, when nothing in it is shadowed: the common case.
    """
    if not shadowed or shadowed.isdisjoint(mapping):
        return mapping
    return {k: v for k, v in mapping.items() if k not in shadowed}


class _BoundNames(NamedTuple):
    """What one scope's own statements bind, by FORM (see
    :func:`_collect_bound_names`). ``bound`` is the union the LEGB ``L`` set is
    built from; ``stored`` and ``imported`` keep apart the two forms INV-dulum
    must not confuse -- a value binding shadows an import of the same name, an
    import binding IS that import."""

    bound: set[str]
    nonlocals: set[str]
    stored: set[str]
    imported: set[str]


def _collect_bound_names(child_nodes: list[ast.AST]) -> _BoundNames:
    """Walk a scope's direct children, collecting names bound by assignment /
    import / ``global`` and, separately, ``nonlocal`` declarations, skipping
    nested function/class subtrees (their own scopes). Shared by
    ``_collect_scope_local_names`` (function scope, which additionally adds
    params), ``_collect_module_local_names`` (module scope) and
    ``_collect_scope_value_names`` (INV-dulum). Each caller applies its own
    params/subtraction; the two that build the LEGB ``L`` set read ``bound``
    and ``nonlocals``, the value collector reads ``stored`` and ``imported``.
    """
    names: set[str] = set()
    nonlocals: set[str] = set()
    stored: set[str] = set()
    imported: set[str] = set()
    scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

    def _walk(nodes: list[ast.AST]) -> None:
        for node in nodes:
            if isinstance(node, scope_boundary):
                # A nested function/class is its OWN scope — its locals (and its
                # def/class name) are not this scope's locals. Skip its subtree.
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
                stored.add(node.id)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.asname or alias.name.split(".")[0])
                    imported.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.asname or alias.name)
                    imported.add(alias.asname or alias.name)
            elif isinstance(node, ast.Global):
                names.update(node.names)
            elif isinstance(node, ast.Nonlocal):
                nonlocals.update(node.names)
            for child in ast.iter_child_nodes(node):
                _walk([child])

    _walk(child_nodes)
    return _BoundNames(names, nonlocals, stored, imported)


def _function_local_aliases(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    resolve: Callable[[str], Symbol | None],
) -> dict[str, Symbol]:
    """``{name: function}`` for each local bound exactly once, by ``name = g``
    with *resolve* naming a function for ``g`` (WI-riloj).

    Python makes a name assigned anywhere in a body local to the WHOLE body,
    so a name with one binding in it holds that value at every call the body
    makes through it (``h = real_target; h()``). Every other binding form
    counts against the name: a parameter, a second assignment, a loop or
    ``with`` target, a lambda or comprehension parameter (a call inside the
    lambda would otherwise see the outer ``h``), an import, a nested ``def``
    or ``class``, an ``except`` or ``match`` capture, and a ``global`` /
    ``nonlocal`` declaration (the name is then not this body's own).
    """
    counts: Counter[str] = Counter()
    args = fn_node.args
    for a in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
        if a is not None:
            counts[a.arg] += 1
    candidates: dict[str, str] = {}
    pending: list[ast.AST] = list(fn_node.body)
    while pending:
        n = pending.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[n.name] += 1
            continue
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            counts[n.id] += 1
        elif isinstance(n, ast.arg):
            counts[n.arg] += 1
        elif isinstance(n, ast.alias):
            counts[(n.asname or n.name).split(".")[0]] += 1
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            counts.update(dict.fromkeys(n.names, 2))
        elif isinstance(n, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and n.name:
            counts[n.name] += 1
        elif isinstance(n, ast.MatchMapping) and n.rest:
            counts[n.rest] += 1
        if (
            isinstance(n, ast.Assign) and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Name)
        ):
            candidates[n.targets[0].id] = n.value.id
        pending.extend(ast.iter_child_nodes(n))
    out: dict[str, Symbol] = {}
    for name, rhs in candidates.items():
        target = resolve(rhs) if counts[name] == 1 else None
        if target is not None and target.kind in ("function", "method"):
            out[name] = target
    return out


def _class_enclosing_functions(
    tree: ast.Module,
) -> dict[int, ast.FunctionDef | ast.AsyncFunctionDef]:
    """``{id(ClassDef): innermost enclosing FunctionDef}`` (WI-muzav-nugak).

    A class body resolves free names in the nearest enclosing FUNCTION scope,
    passing over any enclosing class body, so the walk carries the innermost
    function down through ClassDefs and resets it only at a FunctionDef. A
    class with no enclosing function is absent.
    """
    out: dict[int, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    pending: list[tuple[ast.AST, ast.FunctionDef | ast.AsyncFunctionDef | None]] = [
        (tree, None),
    ]
    while pending:
        node, fn = pending.pop()
        if isinstance(node, ast.ClassDef) and fn is not None:
            out[id(node)] = fn
        inner = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
        pending.extend((child, inner) for child in ast.iter_child_nodes(node))
    return out


def _collect_module_local_names(tree: ast.Module) -> frozenset[str]:
    """Module-scope analog of ``_collect_scope_local_names``: names REBOUND at
    module level (assignment targets / imports). Feeds the module frame's
    ``Scope.local_names`` so the WI-noham receiver_type_hint guard suppresses a
    hint when a module-level variable shadows a same-named class (the
    module-scope twin of the per-function local-shadow guard). ``global`` at
    module scope is a no-op and ``nonlocal`` is illegal there, so the nonlocal
    set is empty; ``def``/``class`` statement names are excluded (they are the
    genuine class/function symbols a hint legitimately points at).
    """
    found = _collect_bound_names(list(ast.iter_child_nodes(tree)))
    return frozenset(found.bound - found.nonlocals)


def _collect_statement_binding_names(child_nodes: list[ast.AST]) -> frozenset[str]:
    """Names a scope binds by STATEMENT rather than by an assignment target.

    Three forms, all invisible to a ``ast.Name`` + ``ast.Store`` walk:

    - ``def X`` / ``class X`` — the statement binds ``X`` in the *enclosing*
      scope even though its body is a new one, so the name is collected and
      the body is not descended into.
    - ``except E as X`` — ``ExceptHandler.name`` is a bare ``str``, not a
      ``Name`` node.
    - ``X := ...`` — a walrus target binds in the enclosing scope, including
      when it sits inside a comprehension (which is why comprehensions are
      descended into here, unlike in the Store-walk that must skip them).

    This is deliberately NOT folded into ``_collect_scope_local_names``: that
    set feeds the LEGB *lookup*, which resolves ``def``/``class`` names to
    their ``NestedDef`` bindings directly and would break if they were
    treated as opaque locals. This is a separate per-function *shadow* set
    (WI-luhah). Every name it
    adds can only turn a retarget resolved -> phantom (a missed retarget),
    never phantom -> resolved, so it is INV-fahub-safe by construction.
    """
    names: set[str] = set()
    own_scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

    def _walk(nodes: list[ast.AST]) -> None:
        for node in nodes:
            if isinstance(node, own_scopes):
                names.add(node.name)  # binds HERE; its body is another scope
                continue
            if isinstance(node, ast.Lambda):
                continue  # own scope, binds no name in this one
            if isinstance(node, ast.ExceptHandler) and node.name:
                names.add(node.name)
            if isinstance(node, ast.NamedExpr) and isinstance(
                node.target, ast.Name,
            ):
                names.add(node.target.id)
            _walk(list(ast.iter_child_nodes(node)))

    _walk(child_nodes)
    return frozenset(names)


def _collect_module_rebound_names(tree: ast.Module) -> frozenset[str]:
    """Module-level names REASSIGNED via an assignment target (``ast.Store``),
    skipping nested function/class scopes.

    Feeds the module-scope ``module_attr_ref`` retarget shadow (WI-luhah /
    INV-fahub): a module-level ``import config as cfg`` followed by ``cfg =
    make_cfg()`` rebinds the alias off its module, so a later ``cfg.CONFIG`` read
    must NOT retarget to the module ``CONFIG``. The module-scope caller otherwise
    passes EMPTY local_bindings, leaving that reassignment unguarded.

    Only reassignment targets are collected — plain ``import config as cfg``
    aliases are deliberately excluded (they are the resolvable alias, the
    load-bearing ``include_import_aliases=False`` distinction from
    ``_collect_local_bindings``; ``_collect_module_local_names`` includes imports
    and so cannot be reused). ``from``-imports need no handling: they populate
    ``symbol_imports`` not ``module_imports``, so a ``from``-imported name never
    reaches the module_attr_ref retarget gate.

    Nested function / class / comprehension / lambda scopes are skipped: a
    comprehension for-target (``[cfg for cfg in ...]``) is comprehension-local
    under Python-3 scoping and must NOT be treated as a module-scope rebind (it
    would over-suppress a valid ``cfg.attr`` retarget).

    The statement-bound forms — ``def cfg`` / ``class cfg`` / ``except E as
    cfg`` / a leaking walrus — bind the name without an ``ast.Store`` target,
    so they are collected by :func:`_collect_statement_binding_names` and
    unioned in. Each genuinely shadows the import alias, and leaving them out
    would mint a confidently-wrong RESOLVED retarget to the module symbol
    (WI-luhah).
    """
    own_scopes = (
        ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
        ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    )
    names: set[str] = set()

    def _walk(nodes: list[ast.AST]) -> None:
        for node in nodes:
            if isinstance(node, own_scopes):
                continue  # nested function/class/comprehension/lambda: own scope
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            for child in ast.iter_child_nodes(node):
                _walk([child])

    _walk(list(ast.iter_child_nodes(tree)))
    return frozenset(names) | _collect_statement_binding_names(
        list(ast.iter_child_nodes(tree)),
    )


def _collect_module_import_aliases(tree: ast.Module) -> frozenset[str]:
    """Module-level names bound by an ``import`` / ``from`` import, skipping
    nested function/class scopes.

    Feeds the module-scope ``references`` retarget shadow (WI-luhah, the
    ``_emit_variable_refs`` sibling / INV-fahub): a module-level ``import mod as
    X`` (or ``from pkg import mod as X``) rebinds the bare name ``X`` off a
    same-named module-level VARIABLE, so a bare ``X`` read must NOT resolve to
    that variable. This is the *opposite direction* from
    ``_collect_module_rebound_names`` (assignment targets, for the
    ``module_attr_ref`` sibling, where an assignment shadows an import alias):
    the variable-reference retarget's wrong case is an import shadowing a var.

    Flow-insensitive (like the function-scope ``_collect_local_bindings``): a
    name that is *both* an import alias and later reassigned to a value
    (``import os as x; x = f(); use(x)``) is shadowed unconditionally, so the
    read stays phantom instead of resolving to the reassigned variable. That is
    the INV-fahub-safe direction — the opposite choice (drop the shadow when the
    name is also assigned) would re-mint a confidently-wrong edge for the
    ``x = 1; import mod as x; use(x)`` order, which no flow-insensitive walk can
    distinguish.
    """
    scope_boundary = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    names: set[str] = set()

    def _walk(nodes: list[ast.AST]) -> None:
        for node in nodes:
            if isinstance(node, scope_boundary):
                continue  # nested scope: its imports are not module-level
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.asname or alias.name)
            for child in ast.iter_child_nodes(node):
                _walk([child])

    _walk(list(ast.iter_child_nodes(tree)))
    return frozenset(names)


def _build_scope_stack(
    caller_id: str,
    enclosing_func_id: dict[str, str],
    nested_by_parent_id: dict[str, dict[str, Symbol]],
    local_names_by_func_id: dict[str, frozenset[str]],
    value_names_by_func_id: dict[str, frozenset[str]] | None = None,
) -> ScopeStack:
    """Materialize the caller's LEGB frame chain.

    Walks ``enclosing_func_id`` from the caller outward to the outermost
    enclosing function, then builds one :class:`Scope` frame per link
    (outermost-first, caller last). Each frame's bindings are the enclosing
    function's nested helpers and local classes (``nested_by_parent_id`` here
    is the caller's merged frame-def table) wrapped as
    :class:`NestedDef` — the only Binding variant produced here — and its
    ``local_names`` carry that function's locally-bound names (for LEGB
    shadowing). A top-level caller yields a single-frame stack, so
    ``lookup_enclosing`` returns ``None`` for every name and resolution
    reduces to the local / import lookups.

    ``value_names_by_func_id`` (INV-dulum) fills each frame's ``value_names``,
    the value-binding half :meth:`ScopeStack.value_shadowed` reads.
    """
    if value_names_by_func_id is None:  # pragma: no cover - defensive default
        value_names_by_func_id = {}
    chain = [caller_id]
    cur = caller_id
    while True:
        nxt = enclosing_func_id.get(cur)
        if nxt is None:
            break
        chain.append(nxt)
        cur = nxt
    chain.reverse()  # outermost-first, caller last
    frames = [
        Scope(
            owner_id=fid,
            bindings={
                name: NestedDef(sym)
                for name, sym in nested_by_parent_id.get(fid, {}).items()
            },
            local_names=local_names_by_func_id.get(fid, frozenset()),
            value_names=value_names_by_func_id.get(fid, frozenset()),
        )
        for fid in chain
    ]
    return ScopeStack(frames=frames)


def _lexical_def(
    name: str, stack: ScopeStack | None, local_symbols: dict[str, Symbol],
) -> Symbol | None:
    """What a bare name is bound to by a ``def`` / ``class`` (or a module-level
    assignment) where it is used.

    The caller's function scopes first (:func:`_frame_defs`): its own frame's
    nested defs and local classes (INV-mofav), and the local CLASSES of the
    functions around it, which a closure reaches before anything the module
    binds. Then the module: a registry key without a dot
    (:class:`FileAnalysis`). A class body is not an enclosing scope, so a
    method or a class nested in a class is never the answer; it is reached
    through its owner (:func:`_class_member`). Imports are the caller's next
    question, and the nested FUNCTIONS of the functions further out its last
    (:meth:`ScopeStack.lookup_enclosing`, kept a last resort on purpose for
    them: it never re-targets a name the module or an import already
    answers).
    """
    found = _frame_defs(stack).get(name)
    return found if found is not None else local_symbols.get(name)


def _frame_defs(stack: ScopeStack | None) -> dict[str, Symbol]:
    """The defs a bare name reaches in the caller's function scopes.

    The caller's own frame (its nested functions and local classes), and the
    local classes of the enclosing functions that no nearer plain local
    hides (:meth:`ScopeStack.lookup_enclosing`). An enclosing function's
    class comes before the module here because that is Python's order: a
    closure of that function reaches the local class by its bare name before
    anything the module binds. An enclosing function's nested FUNCTION is
    not listed: for those the enclosing lookup stays the last resort.
    Empty at a site with no scope stack.
    """
    frames = stack.frames if stack is not None else []
    defs: dict[str, Symbol] = {}
    for frame in frames[:-1]:
        for bound in frame.bindings:
            enclosing = stack.lookup_enclosing(bound) if stack is not None else None
            if enclosing is not None and enclosing.kind == "class":
                defs[bound] = enclosing
    defs.update(stack.immediate_symbols() if stack is not None else {})
    return defs


def _put_class_body_def(
    table: dict[str, Symbol], name: str, symbol: Symbol,
) -> None:
    """Record ``symbol`` as the class body's binding of ``name`` (WI-kutal).

    The runtime class dict is last-write-wins IN SOURCE ORDER: of two ``def``
    / ``class`` statements of one name in one body, the later one is the
    attribute. Methods and nested classes are registered at different points
    of the extraction walk, so the later SOURCE position decides, not the
    later write.
    """
    def _line(sym: Symbol) -> int:
        return sym.span.start_line if sym.span is not None else 0

    current = table.get(name)
    if current is None or _line(symbol) >= _line(current):
        table[name] = symbol


def _self_receiver_class_id(
    stack: ScopeStack,
    func_symbol_by_id: dict[str, Symbol],
    method_to_enclosing_class_id: dict[str, str],
) -> str | None:
    """The id of the class whose instance ``self`` denotes in a caller, or None.

    Found by POSITION, never by name (WI-kutal; INV-mozas / INV-midag):
    Python resolves ``self`` like any other name, so the frame that
    owns it is the INNERMOST function frame that BINDS ``self`` (param or
    assignment). A closure inside a method binds none, so it reads the
    method's; a nested function that declares its own ``self`` param owns it.

    That owner denotes an instance of a class only when it is a METHOD (its
    lexical class comes from the authoritative ``method_to_enclosing_class_id``
    map, WI-supat) and not a ``@staticmethod``, whose ``self`` is whatever
    argument the caller passes. Every other owner -- a module function with a
    ``self`` param, a nested function with its own, a staticmethod -- leaves
    the receiver under-determined, so the answer is None and the call stays
    unresolved (INV-fahub), mirroring the Site-1 hint's guards.
    """
    for frame in reversed(stack.frames):
        if "self" not in frame.local_names:
            continue
        owner = func_symbol_by_id.get(frame.owner_id)
        if owner is None or owner.kind != "method":
            return None
        decorators = {
            d.get("name")
            for d in (owner.meta or {}).get("decorators", [])
            if isinstance(d, dict)
        }
        if "staticmethod" in decorators:
            return None
        return method_to_enclosing_class_id.get(owner.id)
    return None


def _unwind_attribute_chain(
    node: ast.Attribute,
) -> tuple[ast.Name, list[str]] | None:
    """Walk an ``ast.Attribute`` chain back to its root ``ast.Name``.

    Given ``a.b.c.d`` — parsed as
    ``Attribute(Attribute(Attribute(Name('a'), 'b'), 'c'), 'd')`` — returns
    ``(Name('a'), ['b', 'c', 'd'])``. Attributes are returned root-to-leaf.

    Returns ``None`` when the chain's root is not an ``ast.Name`` (e.g.,
    ``f().x.y`` roots at a ``Call``, ``(a+b).c`` at a ``BinOp``). Those
    receivers don't participate in import-qualified call resolution and
    would be misresolved if we pretended they did.
    """
    attrs: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.Attribute):
        attrs.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    attrs.reverse()
    return current, attrs


def _dotted_module_of_call(
    func: ast.Attribute, module_imports: dict[str, str],
    imports: dict[str, tuple[str, str]] | None = None,
) -> str | None:
    """The module a dotted call's path names, or None (WI-lovun).

    ``pkg.sub.deep.deep_fn()`` under ``import pkg.sub.deep`` is
    ``pkg.sub.deep``: the root's import binding joined with every hop but the
    callee. An alias binds the root to its module (``import pkg.sub as s;
    s.deep.f()`` is ``pkg.sub.deep``), and so does a from-import of a
    submodule (``from pkg import sub; sub.deep.f()``, WI-gabak) when *imports*
    is given -- the same single answer :func:`_import_binding_for` gives every
    other bare-name question here. A chain whose root no import binds -- a
    local, ``self``, a builtin -- is not a module path and returns None. Both
    maps are already narrowed to what is live at the call site, so a parameter
    named like the import never reaches here.
    """
    chain = _unwind_attribute_chain(func)
    if chain is None:
        return None
    root, attrs = chain
    bound = _import_binding_for(root.id, imports or {}, module_imports)
    if bound is None or len(attrs) < 2:
        return None
    return ".".join([bound, *attrs[:-1]])


def _dotted_receiver_constant(
    chain_attrs: list[str],
    root_module: str | None,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> Symbol | None:
    """The in-tree module VARIABLE a dotted method call is made on, or None.

    ``pkg.core.CONSTANTS.values()``: the hop before the callee is a
    module-level variable of ``pkg.core``. Only a ``variable`` counts: a
    submodule or a function there is not a constant receiver, and a module
    outside the tree has no symbol to find.
    """
    if root_module is None or len(chain_attrs) < 2:
        return None
    owner = ".".join([root_module, *chain_attrs[:-2]])
    found = _lookup_symbol_by_module(
        global_symbols, owner, chain_attrs[-2], resolver=resolver,
    )
    return found if found is not None and found.kind == "variable" else None


def _walk_dotted_name(
    current: Symbol | None,
    module: str | None,
    attrs: Sequence[str],
    local_symbols: dict[str, Symbol],
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
) -> Symbol | None:
    """Walk the segments after a dotted name's root, the way Python evaluates
    ``root.a.b``: one attribute at a time, from what the root denotes.

    The root is either a declaration (``current``) or an imported module
    (``module``). A hop on a CLASS is a member of its own body
    (:func:`_class_member`), so ``A.B.C`` reaches the class nested two deep
    and ``A.B.go`` its method; a hop on a MODULE is a name the module binds,
    else its submodule (``pkg.sub.A.B`` under ``import pkg.sub``). Anything
    else -- a hop on a function or a variable, a member the class's own body
    does not declare -- is not known here and yields ``None``: there is no
    fallback to the last segment, which would answer ``A.B`` with whichever
    ``B`` was registered last.
    """
    for attr in attrs:
        if current is not None:
            if current.kind != "class":
                return None
            current = _class_member(current, attr, local_symbols, sym_by_path_name)
            if current is None:
                return None
        elif module is not None:
            current = _lookup_symbol_by_module(
                global_symbols, module, attr, resolver=resolver,
            )
            if current is None:
                module = f"{module}.{attr}"
        else:
            return None
    return current


def _resolve_dotted_name(
    parts: Sequence[str],
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
    root_def: Symbol | None = None,
) -> Symbol | None:
    """The declaration a dotted name (``A.B``, ``A.B.go``, ``m.A.B``) denotes.

    The ROOT is resolved first, then the rest is walked from it
    (:func:`_walk_dotted_name`). ``root_def`` is what the caller's scope binds
    the root to by a ``def`` / ``class`` (:func:`_lexical_def`); without one
    the root is a from-import (the class or function it names, or the
    submodule ``from pkg import m`` binds) or an imported module. A root
    nothing binds resolves nothing.
    """
    root = parts[0]
    module: str | None = None
    current = root_def
    if current is None:
        if root in imports:
            origin_module, original = imports[root]
            current = _lookup_symbol_by_module(
                global_symbols, origin_module, original, resolver=resolver,
            )
            if current is None:
                module = f"{origin_module}.{original}"
        elif root in module_imports:
            module = module_imports[root]
        else:
            return None
    return _walk_dotted_name(
        current, module, parts[1:], local_symbols, global_symbols, resolver,
        sym_by_path_name,
    )


#: The kinds a route can dispatch to: a view function, a method, or a class
#: (a class-based view, a Resource). A module variable holding a view
#: (``view = V.as_view()``) is not one.
_ROUTE_HANDLER_KINDS = frozenset({"function", "method", "class"})


def _record_handler_module(
    ctx: UsageContext,
    parts: Sequence[str],
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> None:
    """Write the module a still-unresolved handler reference names onto its
    context, as ``metadata["module_name"]``.

    ``view_name`` keeps only the last segment (``MailSettingsSetup`` for
    ``organizer.MailSettingsSetup.as_view()``), and the name-based resolver
    downstream (``framework_patterns.resolve_deferred_symbol_refs``) then has
    to choose among every class of that name. The reference says which: its
    qualifier, expanded through the import that binds its root (``from
    pretix.control.views import organizer`` gives
    ``pretix.control.views.organizer``). The walk above fails on exactly
    such a reference when the tree was analysed from below its import root,
    and the resolver compares module paths from the end, so the expanded
    name still selects ``control/views/organizer.py``.

    A bare name with no import, or a root the file binds itself, names no
    module and writes nothing.
    """
    root = parts[0]
    if root in imports:
        origin_module, original = imports[root]
        expanded = [origin_module, original, *parts[1:]]
    elif root in module_imports:
        expanded = [module_imports[root], *parts[1:]]
    else:
        expanded = list(parts)
    module = ".".join(expanded[:-1])
    if module:
        ctx.metadata["module_name"] = module


def _resolve_imported_route_handlers(
    analysis: FileAnalysis,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
) -> None:
    """Give each route registration of ``analysis`` whose handler is declared
    in ANOTHER file that handler: on the UsageContext (``symbol_ref``) and on
    the route marker (``meta["handler_ref"]``).

    ``path("x/", views.LoginView.as_view())`` after ``from app import views``,
    ``path("x/", index)`` after ``from .views import index``,
    ``Route("/", endpoints.home)``: the handler expression is a dotted name,
    walked from the import that binds its root
    (:func:`_resolve_dotted_name`). The name alone cannot say which of the
    project's ``LoginView`` classes is meant; the import does. A root no
    import of this file binds, a module outside the tree, or a name that
    walks to no function, method or class leaves the registration as it was,
    for the name-based resolvers downstream.
    """
    for ctx, parts, marker in analysis.deferred_route_refs:
        found = _resolve_dotted_name(
            parts, analysis.symbol_by_name, analysis.imports, global_symbols,
            analysis.module_imports, resolver, sym_by_path_name,
        )
        if found is None or found.kind not in _ROUTE_HANDLER_KINDS:
            _record_handler_module(ctx, parts, analysis.imports, analysis.module_imports)
            continue
        ctx.symbol_ref = found.id
        if marker is not None:
            marker.meta = {**(marker.meta or {}), "handler_ref": found.id}


def _settle_registrations(
    analysis: FileAnalysis,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
) -> None:
    """Finish the registrations of ``analysis`` that went through an import.

    A callee an import binds is walked through it: one that reaches a
    function, method or class of the tree is the repository's own code, so
    the call is an ordinary one and its context is dropped. A handler an
    import binds is walked the same way: a function, method or class of the
    tree becomes ``symbol_ref`` (a class only, where the argument constructs
    it); anything else (a library's object) drops the context.
    """
    dropped: set[int] = set()
    for ctx, handler_parts, callee_parts in analysis.deferred_registrations:
        if callee_parts is not None:
            callee = _resolve_dotted_name(
                callee_parts, analysis.symbol_by_name, analysis.imports,
                global_symbols, analysis.module_imports, resolver, sym_by_path_name,
            )
            if callee is not None and callee.kind in _ROUTE_HANDLER_KINDS:
                dropped.add(id(ctx))
                continue
        if handler_parts is None:
            continue
        found = _resolve_dotted_name(
            handler_parts, analysis.symbol_by_name, analysis.imports,
            global_symbols, analysis.module_imports, resolver, sym_by_path_name,
        )
        if (
            found is None
            or found.kind not in _ROUTE_HANDLER_KINDS
            or (ctx.metadata.get("instance") and found.kind != "class")
        ):
            dropped.add(id(ctx))
            continue
        ctx.symbol_ref = found.id
    if dropped:
        analysis.usage_contexts = [
            u for u in analysis.usage_contexts if id(u) not in dropped
        ]


def _returned_class(
    callee: Symbol | None,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    sym_by_path_name: dict[tuple[str, str], Symbol] | None,
    imports_by_path: dict[str, dict[str, tuple[str, str]]] | None,
) -> Symbol | None:
    """The project class a call to ``callee`` evaluates to an instance of.

    A class constructs itself; a function or method yields the class its
    declared return type names (:func:`_declared_return_type_name`, resolved
    in the defining module first). One answer for the assigned form
    (``b = A.B()`` then ``b.go()``) and the inline one (``A.B().go()``).
    """
    if callee is None:
        return None
    if callee.kind == "class":
        return callee
    if callee.kind in ("function", "method"):
        ret_name = _declared_return_type_name(callee)
        if ret_name:
            return _resolve_return_type_class(
                ret_name, callee, local_symbols, imports, global_symbols,
                resolver, sym_by_path_name, imports_by_path,
            )
    return None


def _resolve_call_target(
    call_node: ast.Call,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str],
    resolver: "SymbolResolver | None" = None,
    inner_scope: dict[str, Symbol] | None = None,
    sym_by_path_name: dict[tuple[str, str], Symbol] | None = None,
    var_types: dict[str, Symbol] | None = None,
    shadowed: frozenset[str] = frozenset(),
) -> Symbol | None:
    """Resolve the target of a call expression to a Symbol.

    Handles:
    - ClassName() -> class symbol
    - module.ClassName() -> class symbol in module
    - pkg.sub.module.ClassName() under ``import pkg.sub.module`` -> the same
    - imported_name() -> resolved symbol
    - ClassName.method() / typed_local.method() -> the method symbol, when
      ``sym_by_path_name`` is supplied, so the caller can read a factory's
      declared return type (WI-fihun). The receiver must
      itself be KNOWN -- a local already in ``var_types`` (checked first, as it
      shadows a same-named class) or a class in scope -- or nothing resolves.
    - Outer.Inner() / Outer.Inner.Deep() / module.Outer.Inner() -> the nested
      class, walked from what the root denotes (:func:`_resolve_dotted_name`),
      in this file or through the import that binds the root.

    ``inner_scope`` is the enclosing-function scope (INV-mofav): when the
    bare name resolves to a nested function in the caller's body, it wins
    over a same-named top-level Symbol (Python LEGB rule).

    ``shadowed`` holds the names the call site's scope binds to a VALUE (a
    parameter, an assignment). A RECEIVER root among them is not the
    module-level class of that name: ``def f(A): A.B()`` constructs whatever
    the caller passed.
    """
    func = call_node.func

    # Simple name: ClassName() or func()
    if isinstance(func, ast.Name):
        name = func.id
        # INV-mofav: enclosing-function scope wins over module scope.
        if inner_scope is not None:
            symbol = inner_scope.get(name)
            if symbol:
                return symbol
        # Check local symbols
        symbol = local_symbols.get(name)
        if symbol:
            return symbol
        # Check imports (with suffix matching)
        if name in imports:
            module_name, original_name = imports[name]
            return _lookup_symbol_by_module(
                global_symbols, module_name, original_name, resolver=resolver
            )

    # Attribute: module.ClassName() or obj.method()
    elif isinstance(func, ast.Attribute):
        if isinstance(func.value, ast.Name):
            receiver_name = func.value.id
            attr_name = func.attr

            # Check if receiver is an imported module (with suffix matching)
            if receiver_name in module_imports:
                module_name = module_imports[receiver_name]
                return _lookup_symbol_by_module(
                    global_symbols, module_name, attr_name, resolver=resolver
                )
            owner = _known_receiver_class(
                receiver_name, var_types, local_symbols, imports,
                global_symbols, resolver, inner_scope, shadowed,
            )
            if owner is not None:
                # A method (``Run.create()``, ``f.build()``) or a class nested
                # in the receiver's class (``Outer.Inner()``).
                member = _class_member(
                    owner, attr_name, local_symbols, sym_by_path_name,
                )
                if member is not None and member.kind in (
                    "method", "function", "class",
                ):
                    return member
        else:
            # A fully dotted module path, ``pkg.sub.mod.Klass()`` under ``import
            # pkg.sub.mod`` -- the spelling _process_call's Case 2g resolves
            # (WI-lovun), with the same lookup. Without it the constructor
            # resolver would type the result as an EXTERNAL
            # ``pkg.sub.mod.Klass``, so ``pkg.sub.mod.Klass().m()`` would mint a
            # stand-in named by an in-tree module (WI-homih, INV-nuzas).
            dotted_module = _dotted_module_of_call(func, module_imports, imports)
            if dotted_module is not None:
                found = _lookup_symbol_by_module(
                    global_symbols, dotted_module, func.attr, resolver=resolver
                )
                if found is not None:
                    return found
            # A dotted name through a CLASS: ``Outer.Inner.Deep()``,
            # ``pkg.mod.Outer.Inner()``, ``Outer.Inner.make()``.
            parts = _dotted_parts(func)
            if parts is not None:
                root_def = (inner_scope or {}).get(parts[0]) or (
                    None if parts[0] in shadowed else local_symbols.get(parts[0])
                )
                found = _resolve_dotted_name(
                    parts, local_symbols, imports, global_symbols,
                    module_imports, resolver, sym_by_path_name, root_def,
                )
                if found is not None and found.kind in (
                    "method", "function", "class",
                ):
                    return found

    return None


def _known_receiver_class(
    receiver_name: str,
    var_types: dict[str, Symbol] | None,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
    inner_scope: dict[str, Symbol] | None = None,
    shadowed: frozenset[str] = frozenset(),
) -> Symbol | None:
    """The class a ``receiver.method()`` receiver is known to be, or None.

    A typed local first (``f = Factory()`` then ``f.build()``), since it
    shadows a same-named class; then the receiver as a class itself, declared
    in the caller's function (``inner_scope``), at module level unless the
    call site binds the name to a value (``shadowed``), or imported
    (``Run.create()``).
    """
    if var_types is not None and receiver_name in var_types:
        return var_types[receiver_name]
    sym = (inner_scope or {}).get(receiver_name) or (
        None if receiver_name in shadowed else local_symbols.get(receiver_name)
    )
    if sym is not None:
        return sym if sym.kind == "class" else None
    return _imported_class(receiver_name, imports, global_symbols, resolver)


def _derived_receiver_module(
    value: ast.expr,
    external_var_types: dict[str, str],
    ctor_type: Callable[[ast.Call], "str | None"] | None = None,
    manager_root: Callable[[ast.expr], "str | None"] | None = None,
) -> str | None:
    """The type an expression yields when it DERIVES from an already-typed receiver.

    ``d / "f.txt"`` and ``d.joinpath("f.txt")`` return a ``pathlib.Path`` when ``d`` is
    one, so the derived value is as good a receiver as its root. The root is typed from
    its annotation or constructor; without this the type is lost at the first derivation and
    ``p.write_text(x)`` degrades to the ``external`` placeholder.

    Recursive on the receiver, so a chain works whether it is written as one expression
    (``d / "a" / "b"``) or several statements. Only members with a
    ``library_signatures`` row propagate (:func:`_member_return_type`), each to the
    type its row declares -- the receiver's own type for a preserving row such as
    pathlib's, another type for ``OpenerDirector.open`` (WI-tumol). Default-deny: a
    member with no row types nothing.

    Returns ``None`` for every shape that is not a rowed derivation of a known-typed
    receiver, which includes numeric ``a / b`` (no hint on the root), ``os.path.join``
    (a module function, not a receiver derivation), and every member with no row.

    ``ctor_type`` resolves a CONSTRUCTOR CALL used as the chain's root —
    ``Path(raw) / "out.txt"`` rather than ``d / "out.txt"``, a common way to build a
    path from a ``Path`` constructor. It is a parameter instead of a
    direct call because the resolver needs this file's per-file import maps, which live
    in an enclosing scope; passing ``None`` keeps the pure-derivation behaviour for any
    caller that has no import context. The signature rows still gate which members
    propagate, so widening the ROOT does not widen the propagation rule.

    ``manager_root`` (WI-gulaz) is the same kind of parameter for the Django
    manager root: the per-block :class:`_DjangoReceiverOracle` that knows
    which ``<instance>.<accessor>`` / ``<Model>.<manager>`` expressions the
    project's relation index owns. Threaded, not global, because the answer
    depends on the block's ``var_types`` and enclosing class.
    """
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div):
        return _preserved_receiver_type(
            value.left, "__truediv__", external_var_types, ctor_type, manager_root,
        )
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        return _preserved_receiver_type(
            value.func.value, value.func.attr, external_var_types, ctor_type,
            manager_root,
        )
    if isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Slice):
        # WI-fasap: a SLICE is a derivation (``qs[:n]`` is another lazy
        # QuerySet), keyed as the ``__getitem__`` member so the signature table
        # decides which types survive it -- pathlib has no such row, Django
        # does. An INDEX subscript is not a derivation but an evaluation; the
        # walker emits it as a ``__getitem__`` call site instead.
        return _preserved_receiver_type(
            value.value, "__getitem__", external_var_types, ctor_type, manager_root,
        )
    return None


def _external_constructor_type(
    call: ast.Call,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    *,
    shadowed: frozenset[str] = frozenset(),
) -> str | None:
    """WI-fuvuj: if ``call`` is a recognized I/O constructor, return the catalog
    module string for the object it constructs; else ``None``.

    - ``func`` is ``ast.Name`` (e.g. ``open``) → bare constructor name, trusted only
      once the name is confirmed to still mean what the table claims (INV-kipor).
    - ``func`` is ``ast.Attribute`` whose chain roots at a known module import
      (``socket.socket``, ``http.client.HTTPConnection``) → the module the root
      binds to, plus every intervening segment, plus the constructor name.
      A root a FROM-import binds (``from defusedcsv import csv``) is resolved
      the same way but admits declared types only (WI-kozaj; see the inline
      comment).

    WI-kozaj: besides a CONSTRUCTION, a call to a library FACTORY whose
    ``library_signatures`` row declares its return type is typed too
    (``csv.writer(f)`` → ``_csv.Writer``); see :func:`_library_producer_type`.
    One function covers both despite its name, because every consumer asks the
    same question of both: "what external type does this call's result have?".

    THE ATTRIBUTE BRANCH WALKS THE WHOLE CHAIN (:func:`_unwind_attribute_chain`).
    Requiring a bare ``ast.Name`` base would make a constructor under a DOTTED
    module structurally unreachable no matter what the table held —
    ``http.client.HTTPConnection(h)`` bases at an ``ast.Attribute``
    (``http.client``), not a ``Name``. Table coverage and reachability are
    different claims; a parity test over the table proves only the former. The
    single-segment case is not special: ``socket.socket`` unwinds to a
    one-element ``attrs`` and takes the same path, so there is one rule here and
    not two that can drift. Depth is not special-cased anywhere — a five-segment
    type added to the YAML resolves without a code change (WI-lifol).

    INV-dulum: ``module_imports`` and ``imports`` are built by an ``ast.walk``
    over the WHOLE FILE, so on their own they cannot see a local binding that
    shadows an imported name -- a parameter named ``socket`` would type
    ``socket.socket(h)`` as the stdlib type, at any chain depth, and a parameter
    named ``open`` would type ``open(p)`` as a file. *shadowed* is the call site's
    value-shadowed names (:meth:`ScopeStack.value_shadowed`); a ROOT name in it
    withholds the type on both branches. It is the only thing that can refuse
    the builtin case, which consults no map. Default empty: a caller with no
    scope information keeps the file-scoped answer.

    The bare-name branch is binding-checked just as the attribute branch verifies its
    base against ``module_imports`` (INV-kipor). Unchecked, ``from decoy_lib import
    open`` would produce a ``file`` receiver, and ``v.read()`` on it would be reported
    as an ``fs_read`` boundary — a filesystem read invented for an object that is not
    a file.

    A binding to something OTHER than the claimed module withholds the hint; the edge
    then degrades to ``external`` and every consumer refuses it as an untyped method
    call. Unbound is trusted only for a genuine builtin — see
    :data:`BUILTIN_CONSTRUCTOR_NAMES` for why that is not "trust by default". The
    comparison is exact: ``pathlib.Path`` is trusted for ``from pathlib import Path``
    and refused for ``from fastapi import Path``. Aliased imports (``from pathlib
    import Path as P``) miss the table by key and so mint nothing — a false negative,
    in the safe direction.

    LIVES AT MODULE LEVEL because it has two consumers in different scopes: the
    per-block closure that types an ASSIGNMENT (``p = Path(raw)``) and
    :func:`_process_call`, which types a chain ROOT (``Path(raw).write_text(x)``).
    Its import maps are parameters rather than closure state, which is what lets both
    consumers share the one binding check instead of each growing a copy of it.
    """
    func = call.func
    if isinstance(func, ast.Name):
        if func.id in shadowed:
            return None
        claimed = EXTERNAL_CONSTRUCTOR_TYPES.get(func.id)
        bound = _import_binding_for(func.id, imports, module_imports)
        if claimed is None:
            return _bound_call_type(bound)
        if bound is None:
            return claimed if func.id in BUILTIN_CONSTRUCTOR_NAMES else None
        # INV-kipor: a table name bound ELSEWHERE is refused the catalogued type;
        # it is still a construction of whatever the import supplied, so
        # ``from decoy import Path`` types a ``decoy.Path`` -- honest, and no row.
        # A binding to a CATALOGUED declaring twin of the claimed type
        # (``from _socket import socket``, WI-zufis) is no decoy: it is typed
        # as itself, a type with the same rows.
        if bound == claimed or (
            bound in EXTERNAL_CONSTRUCTOR_TYPES and _is_declaring_twin(bound, claimed)
        ):
            return bound
        return _bound_call_type(bound)
    if isinstance(func, ast.Attribute):
        chain = _unwind_attribute_chain(func)
        if chain is None:
            return None
        root, attrs = chain
        if root.id in shadowed:
            return None
        if root.id in module_imports:
            qualified = ".".join([module_imports[root.id], *attrs])
            return EXTERNAL_CONSTRUCTOR_TYPES.get(qualified) or _bound_call_type(qualified)
        if root.id in imports:
            # WI-kozaj: a root a FROM-import binds is the OWNER path, as
            # WI-sugom's emission already treats it: ``from defusedcsv import
            # csv`` then ``csv.writer(f)`` is ``defusedcsv.csv.writer``, and
            # ``from urllib import request`` then ``request.build_opener()`` is
            # ``urllib.request.build_opener``. DECLARED TYPES ONLY here -- the
            # catalogue's type table and the signature rows -- and not the
            # PascalCase convention, because a from-imported name is as often a
            # class or an object as a submodule, and typing ``Model.Field(...)``
            # by convention would move the module slot of every later call on
            # its result without a row asking for it.
            module, original = imports[root.id]
            qualified = ".".join([module, original, *attrs] if module else [original, *attrs])
            return EXTERNAL_CONSTRUCTOR_TYPES.get(qualified) or _library_producer_type(
                qualified,
            )
        return None
    return None


def _bound_call_type(bound: str | None) -> str | None:
    """The type a call to the import-resolved callee ``bound`` returns, else ``None``.

    Two routes, in this order, and only these two:

    1. **A library producer row** (:func:`_library_producer_type`): the
       callee's own qualified name is a key in ``library_signatures/python.yaml``
       (or a community companion, or the user's channel). A DECLARED fact
       about what the callee returns, so it is consulted first.
    2. **The PascalCase construction rule** (:func:`_imported_class_instance`).
       A convention, so it yields to a declared row.

    A lowercase callee with no row types nothing, which is the safe direction:
    ``json.dumps`` names a function, not a type (see
    :func:`_call_site_argument_type`).
    """
    return _library_producer_type(bound) or _imported_class_instance(bound)


def _library_producer_type(qualified: str | None) -> str | None:
    """WI-kozaj: the type a LIBRARY PRODUCER call returns, read from its signature row.

    WHY. The construction routes -- a catalogued type name
    (:data:`EXTERNAL_CONSTRUCTOR_TYPES`) or a PascalCase import
    (:func:`_imported_class_instance`) -- do not cover a FACTORY FUNCTION, which
    builds an object too while its name says nothing about the type:
    ``w = csv.writer(f)`` returns a ``_csv.Writer``, so without this
    ``w.writerow(row)`` -- the call that actually carries the data into the file
    -- arrives as ``python:external:0-0:writerow`` and no row can reach it.
    Rowing the FACTORY instead (``csv.writer`` under ``fs_write``) credits the
    write one call early and taints the file argument instead of the row
    (INV-gujoh's shape). Typing the factory's result is what makes the EXECUTOR
    (``_csv.Writer.writerow``) reachable, which ADR-0049 Ruling 3 requires before
    a factory row may be moved to it.

    THE KEY IS THE CALLEE'S IMPORT-RESOLVED QUALIFIED NAME, which is the shape
    ``library_signatures/python.yaml`` already uses for its member rows
    (``pathlib.Path.joinpath``): ``import csv; csv.writer(f)``, ``import csv as
    c; c.writer(f)`` and ``from csv import writer; writer(f)`` all resolve to
    ``csv.writer``. Keying by the RESOLVED name is the INV-kipor binding check
    for free: ``from decoy import writer`` resolves to ``decoy.writer`` and
    matches no row, and an unbound bare ``writer`` (a local def) never reaches
    here.

    READ AT CALL TIME, NOT FROZEN AT IMPORT. ``load_library_signatures`` is
    cached, and reading it here rather than into a module constant means a row
    in the user's ``library_signatures.d`` takes effect in the run that loads
    it (ADR-0047 ruling 3: a channel nothing reads is a lie).

    TO TYPE ANOTHER FACTORY. Add ``<qualified producer>: <returned type>`` to
    the signature rows, and row the executor's methods under that type in
    ``io_primitives``; no analyzer change is needed. For example,
    ``opener = urllib.request.build_opener(); opener.open(url, data)`` is
    ``urllib.request.build_opener: urllib.request.OpenerDirector`` plus an
    ``OpenerDirector.open`` row (WI-dibit). Moving a factory's row to the executor is a
    Ruling 3 removal and still needs its finding-level A/B.

    A MEMBER row answers here for a call written on the class itself
    (``sqlite3.Connection.cursor(conn)``) and, through
    :func:`_member_return_type`, for ``conn.cursor()`` on a typed receiver
    (WI-tumol): one row, both spellings.
    """
    if qualified is None:
        return None
    from hypergumbo_core.library_signatures import load_library_signatures

    return load_library_signatures("python").get(qualified)


def _imported_class_instance(bound: str | None) -> str | None:
    """The instance type an IMPORTED PascalCase name constructs, else ``None``.

    The I/O-catalogue constructor table alone cannot type ``f = Fernet(key);
    f.decrypt(token)``, so without this rule the receiver carries the ``external``
    placeholder and catalogue rows keyed ``Class.method`` (plaintext sources,
    sanitizers) are unreachable (WI-makij, INV-mumov). A called
    name that an import binds and that is PascalCase is a CONSTRUCTION, the same
    convention WI-jubag reads to mint ``instantiates``; the import IS the
    binding, so the instance is typed to the module that actually supplied the
    name (``cryptography.fernet.Fernet``) and a namesake from ``decoy`` names
    ``decoy.<Class>``, never the catalogued row. A lowercase callable is not a
    construction and types nothing, in the safe direction. The catalogue table
    is consulted first by the callers because its ``file`` row for ``open`` is
    synthetic and its leaf-collision withholding is stricter than this.
    """
    if bound is None:
        return None
    leaf = bound.rsplit(".", 1)[-1]
    return bound if leaf[:1].isupper() else None


def _dotted_receiver_name(expr: ast.expr) -> str | None:
    """``svc.conn`` for ``Attribute(Name("svc"), "conn")``; ``None`` off a Name root.

    The key shape :func:`_receiver_type` reads a FIELD PATH under. It is the
    same namespaced form the INV-fibis merge writes for ``self.<field>``, so a
    caller's ``svc.conn`` and the class's own ``self.conn`` are looked up
    identically; a chain rooted at a call or a subscript has no stable name and
    stays with the derivation resolver.
    """
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        inner = _dotted_receiver_name(expr.value)
        return None if inner is None else f"{inner}.{expr.attr}"
    return None


def _receiver_type(
    receiver: ast.expr,
    external_var_types: dict[str, str],
    ctor_type: Callable[[ast.Call], "str | None"] | None = None,
    manager_root: Callable[[ast.expr], "str | None"] | None = None,
) -> str | None:
    """THE single answer to "what external type does this receiver expression have?".

    Four shapes carry a type, and this is the only place that enumerates them:

    * a bare ``ast.Name`` the tracker already typed (``p`` after ``p = Path(raw)``);
    * a DOTTED FIELD PATH off a Name -- ``svc.conn`` after ``svc = Service()``,
      ``self.conn`` inside ``Service`` -- keyed by :func:`_dotted_receiver_name`
      and written by the walker's ``_bind_project_class_fields`` from the map
      the class's own ``__init__`` filled (INV-mumov);
    * an ``ast.Call`` that IS a recognized constructor (``Path(raw)``) — the chain
      ROOT, resolved through ``ctor_type`` so it inherits that resolver's INV-kipor
      binding check rather than re-implementing it; and
    * anything :func:`_derived_receiver_module` recognizes as an allowlisted
      DERIVATION of one of the above (``d / "f"``, ``d.joinpath("f")``).

    IT IS SEPARATE FROM :func:`_preserved_receiver_type` so the emission site can
    ask this question rather than only the narrower "what does this DERIVATION
    preserve?" one: a chain rooted directly at a constructor —
    ``Path(raw).write_text(x)``, which is not a derivation of anything — would
    otherwise match no branch and emit no call edge at all. Keeping it in ONE
    function is deliberate: separate answers to "may I trust this callee?" drift
    apart, so a second copy here is the failure mode rather than a convenience.
    The behavioural parity test is
    ``TestTheOneReceiverTypePredicate::test_inline_and_assigned_forms_agree``, which
    compares the inline and assigned forms of the same shape — a grep-for-the-call
    test would be satisfiable by a third copy that merely looks right.

    ``ctor_type`` is a parameter rather than a direct call because the resolver needs
    this file's per-file import maps, which live in an enclosing scope. Passing
    ``None`` keeps the pure-derivation behaviour for any caller with no import
    context, which is why widening the root cannot widen anything for such a caller.
    """
    if isinstance(receiver, ast.Name):
        return external_var_types.get(receiver.id)
    if isinstance(receiver, ast.Attribute):
        dotted = _dotted_receiver_name(receiver)
        if dotted is not None and dotted in external_var_types:
            return external_var_types[dotted]
    if isinstance(receiver, ast.Call) and ctor_type is not None:
        # A constructor call as the chain's root. ``ctor_type`` carries the same
        # binding check every other constructor row goes through, so a locally
        # defined ``class Path`` is refused here exactly as it is at an assignment.
        # Falling through to the derivation resolver keeps ``Path(x).joinpath("y")``
        # working, where the root is a call but not itself a constructor.
        return ctor_type(receiver) or _derived_receiver_module(
            receiver, external_var_types, ctor_type, manager_root,
        )
    return _derived_receiver_module(
        receiver, external_var_types, ctor_type, manager_root,
    )


def _orm_resolution_quality(
    receiver: ast.expr,
    manager_root_provenance: "Callable[[ast.expr], tuple[str | None, str | None]] | None",
) -> str:
    """``resolution_quality`` for an edge whose module slot is the Django ORM.

    ONE DEFINITION FOR BOTH METHOD-CONSTRUCT ORM EMITTERS. The manager-method
    emitter and the WI-zilag inline-expression emitter can each reach
    :data:`DJANGO_ORM_MODULE` through the accessor-NAME path, and a disclosure
    that covers one of them is worse than none: the consumer
    (``verify_claims.accessor_name_receiver_sites``) would read a partial list
    as the whole population and a clean verdict would go quiet on the half that
    was missed. Two spellings of one fact drift on first edit (L53), so there is
    exactly one here.

    ``"accessor_name"`` means the slot was filled from a name THIS project's
    models declare while nothing at all was known about the root.
    ``"type_inferred"`` means a resolved class owned it, which is what every
    other ORM edge carries.

    PROTOCOL EDGES ARE OUT OF SCOPE HERE BY CONSTRUCTION, not by omission:
    they carry ``call_construct="protocol"``, and every consumer of this
    disclosure filters on ``"method"`` because that is what "a receiver was
    there" means.
    """
    if manager_root_provenance is None:
        return "type_inferred"
    return (
        "accessor_name"
        if manager_root_provenance(receiver)[1] == "accessor_name"
        else "type_inferred"
    )


def _is_django_manager_root(
    receiver: ast.expr,
    manager_root: Callable[[ast.expr], "str | None"] | None,
) -> bool:
    """THE one answer to "is this expression a Django manager?".

    Two markers, one predicate, because the chain root rule in
    :func:`_preserved_receiver_type` and the emission in :func:`_process_call`
    must agree or a chain types where its root did not emit (or the reverse):

    * the literal ``.objects`` attribute -- WI-sozoj's syntactic marker, which
      needs no index and accepts any root; and
    * an expression the block's :class:`_DjangoReceiverOracle` resolves to an
      accessor the relation index owns (``order.payments``, ``self.seat_set``,
      ``event.sponsors``) or to a class-level manager under another name
      (``Checkin.all``) -- WI-gulaz.
    """
    if not isinstance(receiver, ast.Attribute):
        return False
    if receiver.attr == "objects":
        return True
    return manager_root is not None and manager_root(receiver) is not None


def _preserved_receiver_type(
    receiver: ast.expr,
    member: str,
    external_var_types: dict[str, str],
    ctor_type: Callable[[ast.Call], "str | None"] | None = None,
    manager_root: Callable[[ast.expr], "str | None"] | None = None,
) -> str | None:
    """``member``'s return type when invoked on ``receiver``, from its signature row.

    The type question is delegated to :func:`_receiver_type`; what stays here is the
    PROPAGATION rule, which is a separate decision — widening which receivers carry a
    type must not widen which members propagate one, so the signature rows
    (:func:`_member_return_type`) gate this half and nothing else.

    The result is "the type the row declares", not only "the SAME type"
    (WI-tumol). Admitting only rows whose value equals their owner
    (:data:`TYPE_PRESERVING_MEMBERS`) would lose the type at a member returning
    ANOTHER type even though its row says what it is: ``opener.open(url)``
    returns an ``http.client.HTTPResponse`` (``urllib.request.OpenerDirector.open``
    row), and ``resp.read()`` -- the call where the far side's bytes reach the
    program -- would arrive as ``python:external:0-0:read``. A type-preserving
    row is the special case whose value is its owner.
    The Django manager ROOT below stays on the preserving subset: it types no
    receiver, only the result of a QuerySet-returning member on the marker.
    """
    hint = _receiver_type(receiver, external_var_types, ctor_type, manager_root)
    if hint is None:
        # The Django manager marker as a chain ROOT (INV-mumov). The
        # ``.objects`` receiver itself is NOT typed -- typing it would put
        # ``django.db.models`` in the module slot of a project-defined manager
        # method (``Order.objects.create_user()``), a false owner path under
        # ADR-0051 -- but the RESULT of a QuerySet-returning member on it is a
        # QuerySet, and from there the rows in ``library_signatures/python.yaml``
        # carry the type hop by hop. Bounded exactly as the ORM marker bounds
        # its emission (WI-sozoj): a manager root, a closed member set (the
        # yaml), and ``get``/``first``/``create`` excluded because they return a
        # Model instance, which is a project class and carries no module. The
        # root is the ``.objects`` marker or any manager the relation index
        # owns (WI-gulaz), recognised through the one predicate.
        if (
            member in TYPE_PRESERVING_MEMBERS.get(DJANGO_ORM_MODULE, ())
            and _is_django_manager_root(receiver, manager_root)
        ):
            return DJANGO_ORM_MODULE
        return None
    return _member_return_type(hint, member)


def _member_return_type(owner: str, member: str) -> str | None:
    """WI-tumol: the type ``owner.member`` returns, read from its signature row.

    The receiver-hop twin of :func:`_library_producer_type`, and the same row: a
    member's key is its qualified name (``sqlite3.Connection.cursor``), so the
    question "what does ``conn.cursor()`` return when ``conn`` is a
    ``sqlite3.Connection``?" is ``_library_producer_type("sqlite3.Connection.cursor")``.
    Read at call time for the same reason (a user-channel row takes effect in
    the run that loads it). A member with no row returns ``None``: the safe
    direction, the receiver stays untyped.
    """
    return _library_producer_type(f"{owner}.{member}")


#: Special forms of ``typing`` that name no type a value has: ``Any`` says
#: "unknown", a bare ``Final`` "not rebound", a bare ``ClassVar`` "a class
#: attribute", ``TypeAlias`` "an alias". Resolved like a class, each typed its
#: receiver as itself (``x: Any`` made ``x.get()`` a ``type_inferred`` call into
#: ``typing.Any.get``). Abstract types (``typing.Mapping``, ``typing.IO``) are
#: types and are not here. (WI-pizan-botiz)
_TYPING_SPECIAL_FORMS = frozenset(
    f"{module}.{form}"
    for module in ("typing", "typing_extensions")
    for form in ("Any", "Final", "ClassVar", "TypeAlias")
)


def _special_form_assign_view(
    node: ast.AST,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> ast.Assign | None:
    """``x: <special form> = value`` seen as ``x = value``, or ``None``.

    An annotation that is a typing special form says nothing about the value's
    type, so the assignment is typed the way the plain assignment is: from its
    value (an in-repo constructor, a catalogued external constructor, a
    derivation). Any other annotated assignment, and one without a value,
    returns ``None``."""
    if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            and node.value is not None):
        return None
    if _annotation_dotted_name(node.annotation, imports, module_imports) not in _TYPING_SPECIAL_FORMS:
        return None
    return ast.copy_location(ast.Assign(targets=[node.target], value=node.value), node)


def _annotation_dotted_name(
    node: ast.expr,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> str | None:
    """The dotted name an annotation expression resolves to through this file's
    import bindings, special forms included (see :func:`_binding_checked_type_hint`)."""
    if isinstance(node, ast.Name):
        return _import_binding_for(node.id, imports, module_imports)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        root = module_imports.get(node.value.id)
        if root:
            return f"{root}.{node.attr}"
    return None


def _binding_checked_type_hint(
    node: ast.expr,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> str | None:
    """The external dotted type an expression NAMES, resolved through this
    file's import bindings, or ``None``.

    ONE HOME for a question two callers ask: WI-zilag's parameter-annotation
    route (``p: pathlib.Path``) and INV-fibis's call-site route
    (``socket.socket()`` as an argument). They are the same resolution over
    different syntax, and two copies of a bare-name inference drift apart
    (INV-kipor).

    * ``ast.Name`` → whatever an import binds that name to, via
      :func:`_import_binding_for`. An UNBOUND name is a builtin or a
      first-party class and returns ``None``, which is what keeps an in-repo
      ``class Session`` out of the module slot.
    * ``ast.Attribute`` → resolved only when the ROOT is a real module import,
      so an alias expands (``import pathlib as pl`` → ``pl.Path`` becomes
      ``pathlib.Path``) and an unimported root is refused.
    * Everything else — ``Optional[X]``, ``X | None``, forward-reference
      strings, generics, subscripts — returns ``None``. They cannot be pinned
      to one module.
    * A typing special form (``Any``, a bare ``Final`` / ``ClassVar``,
      ``TypeAlias``; :data:`_TYPING_SPECIAL_FORMS`) returns ``None``: it
      names no type the value has (WI-pizan-botiz).

    NOT CATALOGUE-GATED, and that is deliberate rather than an oversight:
    ``requests.Session`` has zero rows in python.yaml (INV-fotav), and
    refusing to name it would keep such an uncatalogued external receiver
    invisible to the uncovered-module disclosure (INV-fibis).
    """
    resolved = _annotation_dotted_name(node, imports, module_imports)
    return None if resolved in _TYPING_SPECIAL_FORMS else resolved


def _call_site_argument_type(
    call: ast.Call,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> str | None:
    """The external TYPE a constructor-shaped argument expression denotes.

    THE ANNOTATION ROUTE AND THIS ROUTE ARE NOT SYMMETRIC. ``p: pathlib.Path`` names a type BY
    CONSTRUCTION — that is what an annotation is. ``x = json.dumps(y)`` has the
    identical AST shape (``module.attr(...)``) and names a FUNCTION, so
    resolving it through import bindings alone asserts ``json.dumps`` is a
    type. Function results are a large share of agreed call-site arguments in
    real code — ``json.dumps``, ``typing.cast``, ``tomlkit.inline_table``,
    ``parse_constraint``, ``get_*`` helpers.

    That is not merely useless. A minted hint lands in the dst's module slot,
    and ``io_boundary._module_matches`` does BIDIRECTIONAL SUBSTRING matching,
    so ``json.dumps`` can match a catalogue module ``json`` — a confident false
    boundary AND a false taint sink, the same failure class as using raw
    annotation text (WI-zilag). So the argument
    must be shown to name a type, by one of two routes:

    1. **The receiver-type catalogue already knows this constructor.**
       ``_external_constructor_type`` types ``f = open(p)`` /
       ``s = socket.socket()`` (WI-fuvuj), and it is binding-checked
       (INV-kipor). Lowercase type names like ``socket.socket`` come through
       here, which is why route 2 alone would not do.
    2. **The resolved path's final segment is PascalCase.** PEP 8's class
       convention, and about as strong as naming conventions get in Python.
       This is the route that admits ``requests.Session``, which route 1
       CANNOT: requests has zero rows in python.yaml (INV-fotav), and refusing
       it would keep that receiver invisible (INV-fibis).

    A convention is a heuristic and this says so rather than dressing it up.
    What makes it acceptable here is the direction of its errors: a
    lowercase-named class is refused (a false negative, silence), while the
    thing it prevents is a false boundary asserted with confidence.
    """
    catalogued = _external_constructor_type(call, imports, module_imports)
    if catalogued is not None:
        return catalogued
    hint = _binding_checked_type_hint(call.func, imports, module_imports)
    if hint is None:
        return None
    final = hint.rsplit(".", 1)[-1]
    return hint if final[:1].isupper() else None


def _scope_local_external_types(
    body: list[ast.stmt],
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> dict[str, str]:
    """``{local name: external dotted type}`` for ``x = SomeExternalType(...)``
    inside one scope.

    A miniature of what ``process_code_block`` tracks, needed BEFORE edge
    extraction runs because the call-site pass has to know what
    ``send(s, ...)`` is passing. Deliberately small: constructor assignments
    only, no derivation chains and no ``with`` binding, because the shape this
    serves is ``s = socket.socket(); send(s, ...)`` and every widening
    here mints a hint that is TRUSTED downstream.

    A name assigned two different external types in one scope is DROPPED
    rather than resolved by source order. The walk is order-insensitive (it
    uses ``ast.walk``), so "last assignment wins" would be a claim this pass
    cannot actually support.
    """
    seen: dict[str, set[str]] = {}
    for node in body:
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Assign) or not isinstance(
                sub.value, ast.Call,
            ):
                continue
            hint = _call_site_argument_type(
                sub.value, imports, module_imports,
            )
            if hint is None:
                continue
            for target in sub.targets:
                if isinstance(target, ast.Name):
                    seen.setdefault(target.id, set()).add(hint)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def _collect_call_site_param_types(
    tree: ast.Module,
    symbol_by_name: dict[str, "Symbol"],
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    global_symbols: dict[tuple[str, str], "Symbol"],
    resolver: "SymbolResolver | None" = None,
) -> dict[tuple[str, int], set[str]]:
    """``{(callee symbol id, positional index): {external types passed}}``.

    The collection half of call-site parameter typing (INV-fibis). Run per file BEFORE edge extraction,
    then merged across files in :func:`analyze_python` — the call site is
    frequently not in the callee's file, so a per-file map would miss the
    shape entirely.

    SCOPE, and each exclusion is load-bearing rather than a stub:

    * **Bare-name callees only** (``send(...)``). A call through a receiver
      (``obj.send(...)``) needs receiver typing to resolve its callee, which is
      the thing being computed; using it would be circular.
    * **Positional arguments only.** A keyword argument could be bound by
      parameter name, but no shape this serves needs it, and each widening adds
      trusted-hint surface.
    * **Callee kind ``function`` OR ``class``.** A bare-name call cannot target
      a bound METHOD, so a method callee's positions would be off by one against
      ``self`` with nothing to tell us so. A ``class`` callee is a CONSTRUCTOR
      call and is admitted (INV-fibis interprocedural half): its argument
      positions are recorded as written, 0-based from the first argument, which
      is what a caller sees. The off-by-one against ``__init__``'s own parameter
      list -- where the same argument is at index 1, after ``self`` -- is
      applied by the CONSUMER via ``position_offset``, once, in
      :func:`_extract_external_param_types`. Normalising here instead would
      require resolving the class to its ``__init__`` symbol, which for a
      cross-file class means a symbol table this function does not have.
    * The set is returned UNRESOLVED (one entry per observed type) so the
      merge can apply the agreement rule across files; collapsing per file
      would let two files disagree silently.
    """
    hints: dict[tuple[str, int], set[str]] = {}
    scopes: list[list[ast.stmt]] = [tree.body]
    for node in walk_module(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append(node.body)
    for body in scopes:
        locals_ = _scope_local_external_types(body, imports, module_imports)
        for stmt in body:
            for sub in ast.walk(stmt):
                if not isinstance(sub, ast.Call) or not isinstance(
                    sub.func, ast.Name,
                ):
                    continue
                callee = symbol_by_name.get(sub.func.id)
                if callee is None and sub.func.id in imports:
                    module_name, original = imports[sub.func.id]
                    callee = _lookup_symbol_by_module(
                        global_symbols, module_name, original, resolver=resolver,
                    )
                if callee is None or callee.kind not in ("function", "class"):
                    continue
                for pos, arg in enumerate(sub.args):
                    if isinstance(arg, ast.Starred):
                        break
                    hint = None
                    if isinstance(arg, ast.Name):
                        hint = locals_.get(arg.id)
                    elif isinstance(arg, ast.Call):
                        hint = _call_site_argument_type(
                            arg, imports, module_imports,
                        )
                    if hint is not None:
                        hints.setdefault((callee.id, pos), set()).add(hint)
    return hints


def _import_binding_for(
    name: str,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
) -> str | None:
    """The dotted path ``name`` is import-bound to in this file, else ``None``.

    The single answer to "does an import in this file rebind this bare name, and
    to what?" — the question every bare-name inference here must ask before
    treating an identifier as evidence, among them the WI-supat receiver-type
    guard (:func:`_receiver_type_id_trustworthy`) and the WI-fuvuj
    external-constructor inference (:func:`_external_constructor_type`). One
    answer for all keeps them from drifting apart (INV-kipor).

    ``None`` means *unbound*, which for a bare name means the builtin — that is
    what makes plain ``open(p)`` still infer a file receiver.

    WHY CALLERS COMPARE THE RESULT BY EQUALITY AND NOT VIA
    :func:`io_boundary._module_matches`. That predicate answers a deliberately
    permissive question — "could this module *hint* refer to the catalogued
    module?" — and so accepts an unqualified reference as a component suffix of a
    qualified name. It returns True for ``mylib.pathlib.Path`` against
    ``pathlib.Path`` and for ``mypkg.file`` against ``file``, i.e. it trusts
    exactly the vendored/shadowed bindings a binding check exists to refuse.
    Binding identity is a different question from hint compatibility, so it gets
    its own comparison rather than reusing one whose permissiveness is a feature
    elsewhere.
    """
    binding = imports.get(name)
    if binding is not None:
        module, original = binding
        return f"{module}.{original}" if module else original
    return module_imports.get(name)


def _binding_in_tree(
    module: str,
    name: str,
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> bool:
    """Whether ``from <module> import <name>`` binds something of this repository.

    WI-gabak. Two tests, either suffices. The module's top-level package is a
    top-level package of the registry (``SymbolResolver.module_in_tree``):
    root-anchored, so a generated ``mlflow.protos.x_pb2`` that defines no
    symbol is in, and the external ``tensorflow`` is out although mlflow has
    a ``mlflow.tensorflow`` flavour. Or the pair resolves to a registered
    symbol through the suffix-aware lookup Case 1 resolves the import with,
    which also finds a class re-exported through a package ``__init__`` in a
    layout whose modules are not rooted at the package.
    """
    if resolver is None:
        from hypergumbo_core.symbol_resolution import SymbolResolver
        resolver = SymbolResolver(global_symbols)
    return resolver.module_in_tree(module) or (
        _lookup_symbol_by_module(global_symbols, module, name, resolver=resolver)
        is not None
    )


def _from_import_receiver_path(
    name: str,
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    resolver: "SymbolResolver | None",
) -> str | None:
    """The import-anchored path of a from-imported root OUTSIDE the tree, else ``None``.

    WI-gabak. ``from flask import request`` binds ``request`` to
    ``flask.request``; a chain on it (``request.args.get()``, ``request.data``)
    is a read of that object, and the catalogue keys such rows by the
    receiver's import-anchored path the way it keys ``os.environ`` -- a path,
    not necessarily a module. ``None`` when no from-import binds *name*, and
    when the binding is of this repository (:func:`_binding_in_tree`),
    whatever the name is: a class, a class re-exported through a package
    ``__init__``, a submodule, a name a generated module defines at import
    time. Two reasons. A path minted under a module of the project is the
    workspace-prefixed phantom INV-nuzas forbids. And the ``external``
    placeholder is what the downstream recovery passes key on:
    ``rules.Klass.check(n)`` under ``from pkg import rules`` is recovered to
    the real method by the method-call-recovery linker (WI-gigoz) from the
    placeholder plus the caller's class hint, and a qualified slot would take
    it out of that linker's purview.
    Both builders of *imports* skip an import whose module they could not
    resolve, so the module half is never empty here.
    """
    binding = imports.get(name)
    if binding is None:
        return None
    module, original = binding
    if _binding_in_tree(module, original, global_symbols, resolver):
        return None
    return f"{module}.{original}"


def _receiver_type_id_trustworthy(
    recv_sym: Symbol,
    class_name_counts: dict[str, int],
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    local_symbols: dict[str, Symbol],
) -> bool:
    """WI-supat: whether a concrete receiver-type id is safe to stamp.

    The Site-2 receiver-type inference is bare-name-based (last-write-wins
    ``symbol_by_name`` / local-first annotation resolution), so a concrete id is
    only trustworthy under BOTH conditions:

    1. **File-unique short name** — with >=2 same-short-name ``ClassDef``s in the
       file the inference could have hit the wrong twin (``class_name_counts``).
    2. **Not import-shadowed** — when the resolved type IS the in-file class of
       that name (``local_symbols.get(name) is recv_sym``) but a same-name import
       exists (``name in imports``/``module_imports``), a later
       ``from x import Name`` rebinds the name at runtime (Python last-binding-
       wins), so the local-first-resolved type is the WRONG class. This is
       *precise*, not blanket: a correctly cross-file-resolved imported type
       (``recv_sym`` is NOT the local symbol) keeps its id, preserving the
       cross-file collision-recovery this feature exists for.

    When it returns ``False`` the producer omits the id and the linker falls back
    to the safe name+ambiguity-guard path (biases to unresolved on a collision).
    """
    if class_name_counts.get(recv_sym.name, 0) > 1:
        return False
    return not _import_shadowed(recv_sym, imports, module_imports, local_symbols)


def _import_shadowed(
    recv_sym: Symbol,
    imports: dict[str, tuple[str, str]],
    module_imports: dict[str, str],
    local_symbols: dict[str, Symbol],
) -> bool:
    """Is ``recv_sym`` a class of this file whose name an import of the file
    also binds? Python's later binding wins, so the local-first typing that
    produced ``recv_sym`` may name the wrong class; and the shared pass, asked
    for that NAME (``receiver_type_hint``), answers with the file's own
    declaration first (ADR-0064's rule for a table of files, where declaring
    and importing one name is not code that compiles). Such a receiver goes
    out with no type at all: unresolved rather than a guess."""
    return (
        local_symbols.get(recv_sym.name) is recv_sym
        and _import_binding_for(recv_sym.name, imports, module_imports) is not None
    )


def _is_django_model_instance(
    receiver: ast.expr,
    oracle: "_DjangoReceiverOracle | None",
    enclosing_class: str | None,
    local_symbols: dict[str, Symbol],
) -> bool:
    """Does ``receiver`` denote an instance of a Django MODEL? (WI-gamas)

    The gate on the ORM instance-write re-key. Asked of the relation index
    first, through the oracle, which resolves ``self``, a Name the walker
    typed, and a forward-relation hop, and tests the result against the
    repo-wide model lineage.

    :func:`_class_directly_extends_django_model` remains as the FALLBACK, for
    the ``self`` receiver only, because the index is absent for a repository
    with no Django model at all and skips a class whose short name is not
    unique in its file. Removing it would silently narrow the direct-base rule
    (WI-sozoj) on exactly those files.
    """
    if oracle is not None and oracle.model_instance(receiver) is not None:
        return True
    return (
        isinstance(receiver, ast.Name)
        and receiver.id == "self"
        and enclosing_class is not None
        and _class_directly_extends_django_model(enclosing_class, local_symbols)
    )


def _django_orm_attribute_write(
    func: ast.Attribute,
    oracle: "_DjangoReceiverOracle | None",
) -> ExternalRef | None:
    """``<receiver>.save()`` / ``.delete()`` through an ATTRIBUTE receiver, as
    the ORM write it is, or ``None`` (WI-kufok).

    ``_process_call``'s bare-Name branch re-keys an instance write on its own;
    without this, ``self.order.save()`` (the Site-3 branch) and
    ``pos.order.delete()`` (the chain branch) would emit the ``external``
    placeholder whatever typed the receiver. The oracle already types those receivers --
    a declared ``ForeignKey``, a setUp fixture field, a relation off a typed
    local -- so this asks it, at every emit site that can see one.

    REFUSED WHEN THE MODEL OVERRIDES THE METHOD. That call is the project's own
    ``save``, and WI-sihoh types the write at its ``super().save()``; re-keying
    here too would report one logical write twice. The bare-Name branch gets
    the same refusal for free, from resolution winning its first-party edge.
    """
    if oracle is None or func.attr not in DJANGO_ORM_INSTANCE_WRITE_METHODS:
        return None
    if oracle.model_instance(func.value) is None or _django_lineage_overrides(
        func.value, func.attr, oracle,
    ):
        return None
    return ExternalRef(lang="python", module_path=DJANGO_ORM_MODULE, name=func.attr)


def _django_lineage_overrides(
    receiver: ast.expr,
    method: str,
    oracle: "_DjangoReceiverOracle | None",
) -> bool:
    """True iff ``receiver`` is a Django model instance whose PROJECT lineage
    (the class or an in-repo base) defines ``method``.

    Then ``<receiver>.<method>()`` reaches the project's override, not
    Django's own, and the override's ``super()`` call is where the ORM write
    is typed (WI-sihoh). The one refusal both instance-write re-key sites
    apply: the attribute receiver (WI-kufok) and the bare ``Name`` receiver,
    which needs it because Case 2a does not bind an inherited override by
    bare name (WI-kutal).
    """
    if oracle is None:
        return False
    model = oracle.model_instance(receiver)
    return model is not None and oracle.index.defines_on_lineage(model, method)


def _class_directly_extends_django_model(
    class_key: str,
    local_symbols: dict[str, Symbol],
) -> bool:
    """WI-sozoj: True iff the named class DIRECTLY subclasses django ``models.Model``.

    Gates the ORM instance-write re-key (``self.save()``/``self.delete()`` →
    db_write). Deliberately DIRECT-base and dotted-form only
    (``class Order(models.Model)`` / ``class Order(django.db.models.Model)``) —
    the unambiguous Django idiom. A transitive base
    (``Order(LoggedModel)``, ``LoggedModel(models.Model)``) or a bare ``Model``
    base degrades to invisible: INV-tapat precision-safe, a missed ORM write
    rather than a mis-tagged non-ORM call. The reachability linker
    (``django_orm_dispatch``) owns the transitive / short-name-collision case for
    its orthogonal ``dispatches_to`` concern; io classification stays narrow here.

    ``class_key`` is the class's registry key (:func:`_class_key`). Reads
    ``base_classes`` off that class symbol (the same metadata the inheritance
    linker consumes); returns False for an unknown name, a
    non-class symbol, or a class without base metadata.
    """
    sym = local_symbols.get(class_key)
    if sym is None or sym.kind != "class" or not sym.meta:
        return False
    bases = sym.meta.get("base_classes") or []
    return any(base in DJANGO_MODEL_BASES for base in bases)


# Where the mode argument sits for each dual-classified primitive comes from
# core's table (``io_boundary.mode_argument_for``), the one home INV-kaduh
# gave that fact so no analyzer keeps a private copy that drifts: this
# analyzer kept one, and the next dual row (TarFile's classmethod
# constructors, argparse.FileType) was missing from it.


def _io_mode_literal(call_node: ast.Call) -> str | None:
    """The mode string of an ``open``-style call, when statically knowable.

    Returns ``None`` for a computed mode (``open(p, m)``) and for an absent
    one (``open(p)``). Both are recorded as absence rather than guessed:
    :func:`hypergumbo_core.io_boundary.resolve_mode_boundary` applies the
    language default, and inventing ``"w"`` on suspicion would rebuild the
    false-positive population this machinery exists to remove.
    """
    func = call_node.func
    short = (
        func.id if isinstance(func, ast.Name)
        else func.attr if isinstance(func, ast.Attribute)
        else None
    )
    from hypergumbo_core.io_boundary import mode_argument_for

    spec = mode_argument_for("python", short or "")
    if spec is None:
        return None
    position, keyword = spec.position, spec.keyword
    for kw in call_node.keywords:
        if kw.arg == keyword:
            value = kw.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            return None
    if len(call_node.args) > position:
        arg = call_node.args[position]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _stamp_io_mode(
    edges: list[Edge], first_new: int, call_node: ast.Call,
) -> None:
    """Record the call's mode literal on the edges that call just produced.

    Applied ONCE, at ``_process_call``'s single invocation, over
    ``edges[first_new:]`` — rather than at each ``Edge.create`` site inside
    it, which is the shape that drifts. Keyed on the exact ``ast.Call`` node,
    not on a line number: a line-granular key cannot tell two calls on one
    line apart (ADR-0038).
    """
    mode = _io_mode_literal(call_node)
    if mode is None:
        return
    for edge in edges[first_new:]:
        if edge.meta is None:
            edge.meta = {}
        edge.meta["io_mode"] = mode


LITERAL_ONLY_ARG_SHAPE = "literal_only"


def _receiver_cannot_carry_taint(
    call_node: ast.Call, module_imports: dict[str, str]
) -> bool:
    """True when this call has no receiver, or a receiver that is a MODULE.

    THE RECEIVER IS HALF THE QUESTION. Taint models a flow as the tainted
    value being an argument to the sink call OR THE RECEIVER OF IT. An
    argument-only rule would stamp::

        Path(DATA_DIR).mkdir(parents=False, exist_ok=True)

    -- both arguments literal, so "cannot carry taint" -- while ``DATA_DIR`` is
    an environment read and the receiver decides WHICH DIRECTORY IS CREATED.
    Stamping such calls silences real findings (``f.write(literal)``,
    ``logger.warn(literal)`` likewise).

    Two shapes are provably safe, and nothing else is:

    * a bare ``Name`` call -- ``open(...)``, ``ZipFile(...)`` -- has no receiver;
    * ``module.attr(...)`` where the receiver name is a known imported module.
      A module is not a value the taint walk can reach.

    Every other receiver is a value, and a value may be tainted. That includes
    ones that look inert (``logger.warn``): proving a module-level logger is
    untainted needs analysis this producer does not do, and the cost of being
    wrong is a silenced security finding.
    """
    func = call_node.func
    if isinstance(func, ast.Name):
        return True
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id in module_imports
    return False


def _call_arg_shape(call_node: ast.Call) -> str | None:
    """``'literal_only'`` when every argument here is provably a literal.

    ARGUMENTS ONLY -- the receiver is a separate question, answered by
    :func:`_receiver_cannot_carry_taint`, and BOTH must hold before stamping.

    INV-fubag. Returns None -- "cannot prove it" -- for everything else, and
    that asymmetry is the whole safety argument. The consumer is taint's
    ``_sink_call_can_carry_taint`` gate, which SILENCES a finding when this is
    stamped, so an over-stamp is a false negative on a security analysis while
    an under-stamp is only a missed precision win. Every construct we do not
    positively recognise as constant must therefore fall through to None:

    * ``f(*args)`` / ``f(**kw)`` hide the argument list entirely.
    * ``f(x)`` / ``f(dir=x)`` pass a name that may be bound to tainted data.
    * ``f(x + '/s')`` and ``f(f'{x}')`` LOOK constant and are not — an f-string
      is ``ast.JoinedStr``, not ``ast.Constant``, and interpolates.

    A call with NO arguments is the vacuous case and is stamped: ``all([])`` is
    True, and a call passing nothing cannot pass the tainted value. That is the
    shape of the common false positives this stamp removes
    (``tempfile.TemporaryDirectory()``, ``TemporaryFile()``; see
    docs/measurements/0003).
    """
    if any(isinstance(arg, ast.Starred) for arg in call_node.args):
        return None
    if any(kw.arg is None for kw in call_node.keywords):
        return None
    values: list[ast.expr] = list(call_node.args)
    values.extend(kw.value for kw in call_node.keywords)
    if all(isinstance(v, ast.Constant) for v in values):
        return LITERAL_ONLY_ARG_SHAPE
    return None


def _stamp_call_arg_shape(
    edges: list[Edge],
    first_new: int,
    call_node: ast.Call,
    module_imports: dict[str, str],
) -> None:
    """Stamp ``call_arg_shape`` on the call-family edges *call_node* just emitted.

    STAMPED IN ONE PLACE ON PURPOSE. ``_process_call`` emits call edges from
    many separate ``Edge.create`` sites, and a per-site stamp would be one
    copy of the rule per site — and private copies drift (e.g. by omitting
    ``instantiates``). Stamping the slice of ``edges`` that this call appended
    covers every existing site and every site added later, for free.

    Scoped to the CALL FAMILY because that is the key's declared
    ``applicable_edge_types``: the question "what can these arguments carry"
    does not arise for an edge that is not an invocation.
    """
    if not _receiver_cannot_carry_taint(call_node, module_imports):
        return
    shape = _call_arg_shape(call_node)
    if shape is None:
        return
    for edge in edges[first_new:]:
        if edge.edge_type not in call_family_edge_types():
            continue
        meta = dict(edge.meta or {})
        meta["call_arg_shape"] = shape
        edge.meta = meta


#: Builtins whose call builds a value of the builtin type they name. A receiver
#: holding one is never an instance of a class the repository declares.
_BUILTIN_VALUE_CONSTRUCTORS = frozenset({
    "bool", "bytearray", "bytes", "complex", "dict", "float", "frozenset",
    "int", "list", "set", "str", "tuple",
})

#: Expressions whose value is a builtin one by their syntax alone: a literal,
#: an f-string, a display, a comprehension, a generator expression.
_BUILTIN_VALUE_SYNTAX = (
    ast.Constant, ast.JoinedStr, ast.List, ast.Tuple, ast.Dict, ast.Set,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)


def _receiver_value_bindings(
    scope: ast.FunctionDef | ast.AsyncFunctionDef | ast.Module,
) -> dict[str, list[ast.expr] | None]:
    """Every value each name of *scope*'s own namespace is assigned, or ``None``.

    *scope* is a function, or a module for its global names: there a
    ``global`` statement in any function of the module also makes the name
    ``None``, since that function may rebind it.

    A name maps to the right-hand sides of its plain assignments (``x = v``,
    ``x: T = v``, ``x := v``) when those are ALL of its bindings in the
    scope. Any other binding -- a parameter, a loop or comprehension
    target, a ``with`` / ``except`` target, an augmented assignment, an
    unpacking, an import, a ``global`` / ``nonlocal``, a nested ``def`` or
    ``class``, a lambda parameter, a ``match`` capture -- makes it ``None``:
    the value then comes from somewhere this table cannot read. A name the
    scope never binds is absent (for a function: a module global or a
    closure variable, see :func:`_receiver_values`).

    FLOW-INSENSITIVE ON PURPOSE. Every assignment anywhere in the body counts,
    whatever branch it sits in, so a receiver is described by every value it
    can hold rather than by the one written last. Nested ``def`` / ``class``
    bodies are other scopes and are not entered; their calls are their own.
    """
    table: dict[str, list[ast.expr] | None] = {}

    def unknown(name: str) -> None:
        table[name] = None

    def assigned(name: str, value: ast.expr) -> None:
        values = table.setdefault(name, [])
        if values is not None:
            values.append(value)

    def target_names(target: ast.AST) -> list[str]:
        """The names a target BINDS: through tuples, lists and starred
        elements, never into a subscript or attribute (``x[i] = v`` and
        ``x.a = v`` read ``x``, they do not rebind it)."""
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            return [name for elt in target.elts for name in target_names(elt)]
        if isinstance(target, ast.Starred):
            return target_names(target.value)
        return []

    if isinstance(scope, ast.Module):
        for node in walk_module(scope):
            if isinstance(node, ast.Global):
                for name in node.names:
                    unknown(name)
    else:
        args = scope.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs,
                    args.vararg, args.kwarg):
            if arg is not None:
                unknown(arg.arg)

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            unknown(node.name)
            return
        if isinstance(node, ast.Lambda):
            for name in (a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)):
                unknown(name)
            return
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned(target.id, node.value)
                else:
                    for name in target_names(target):
                        unknown(name)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.value is not None:
                assigned(node.target.id, node.value)
        elif isinstance(node, ast.NamedExpr):
            assigned(node.target.id, node.value)
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)):
            for name in target_names(node.target):
                unknown(name)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            for name in target_names(node.optional_vars):
                unknown(name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            unknown(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                unknown((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                unknown(name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            unknown(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            unknown(node.rest)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for stmt in scope.body:
        visit(stmt)
    return table


def _receiver_values(
    name: str,
    own: Mapping[str, list[ast.expr] | None] | None,
    module: Mapping[str, list[ast.expr] | None] | None,
    enclosing_bound: frozenset[str],
) -> list[ast.expr] | None:
    """The values a receiver ``name`` can hold at a call, or ``None``.

    Read from the caller function's own table (*own*); for a name the
    function does not bind and no enclosing function binds either
    (*enclosing_bound*), from the module's (*module*): Python resolves such a
    name to the module global. Module-level code's *own* table is the
    module's.
    """
    if own is not None and name in own:
        return own[name]
    if name in enclosing_bound or module is None:
        return None
    return module.get(name)


def _receiver_value_facts(
    values: Sequence[ast.expr], shadowed: Callable[[str], bool],
) -> dict[str, object]:
    """What the code states about where a receiver's value comes from.

    *values* is every expression the receiver can hold. Returns
    ``{"receiver_builtin_value": True}`` when each is a builtin value (by
    syntax, or a call of a builtin value constructor whose name *shadowed*
    says no binding in scope rebinds), ``{"receiver_produced_by": name}`` when each
    that is not a builtin value is the result of a call of callables of that
    one short name (``F.col(c)`` -> ``col``, ``Cls.make()`` -> ``make``),
    and ``{}`` otherwise -- any value of another shape (a name, an attribute,
    a subscript, an ``await``), or calls of two different names. ``{}`` says
    nothing; the two facts are statements the method-call-recovery linker
    may refuse a guess on (WI-sisam).
    """
    callees: set[str] = set()
    for value in values:
        if isinstance(value, _BUILTIN_VALUE_SYNTAX):
            continue
        if not isinstance(value, ast.Call):
            return {}
        func = value.func
        if isinstance(func, ast.Name):
            if func.id in _BUILTIN_VALUE_CONSTRUCTORS and not shadowed(func.id):
                continue
            callees.add(func.id)
        elif isinstance(func, ast.Attribute):
            callees.add(func.attr)
        else:
            return {}
    if not values or len(callees) > 1:
        return {}
    if not callees:
        return {"receiver_builtin_value": True}
    return {"receiver_produced_by": callees.pop()}


def _call_stub(
    caller: Symbol,
    callee: str,
    line: int,
    run_id: str,
    *,
    module: str = "external",
    dst_ref: ExternalRef | None = None,
    call_construct: str | None = None,
    instantiates: bool = False,
    receiver_type_hint: str | None = None,
    enclosing_class: str | None = None,
    inherited_field_receiver: str | None = None,
    qualifier: str | None = None,
    super_receiver: bool = False,
    meta: Mapping[str, object] | None = None,
) -> Edge:
    """A call (or construction) of a Python caller that the analyzer does not
    bind, reported as every analyzer reports one: ``make_unresolved_edge``,
    with the facts the shared call resolution reads (ADR-0064): the type of
    a typed receiver, the owner the call site names (``qualifier``), the
    class a ``self`` / ``super()`` call is made in, the field of a
    ``self.field.m()``. ``module`` is the module slot of the stub's id (a
    module or receiver type the call is known to leave the tree for, else
    ``external``); ``dst_ref`` is passed only where it is not the one the
    slot implies.

    ``meta``: the keys that are this analyzer's own and no fact of the shared
    pass: ``framework_dispatch``, ``resolution_quality``, ``io_target_kind``,
    the class ids ``receiver_type_id`` / ``enclosing_class_id`` beside a
    hint (WI-supat), and where an untyped receiver's value comes from
    (``receiver_builtin_value`` / ``receiver_produced_by``,
    :func:`_receiver_value_facts`)."""
    edge = make_unresolved_edge(
        "python", caller.id, callee, line, PASS_ID, run_id,
        module_hint=module, dst_ref=dst_ref, call_construct=call_construct,
        instantiates=instantiates, receiver_type_hint=receiver_type_hint,
        enclosing_class=enclosing_class,
        inherited_field_receiver=inherited_field_receiver,
        qualifier=qualifier, super_receiver=super_receiver,
    )
    if meta and edge.meta is not None:
        edge.meta.update(meta)
    return edge


def _process_call(
    call_node: ast.Call,
    caller_symbol: Symbol,
    local_symbols: dict[str, Symbol],
    imports: dict[str, tuple[str, str]],
    global_symbols: dict[tuple[str, str], Symbol],
    module_imports: dict[str, str],
    var_types: dict[str, Symbol],
    edges: list[Edge],
    resolver: "SymbolResolver | None" = None,
    sym_by_path_name: dict[tuple[str, str], Symbol] | None = None,
    *,
    run_id: str,
    stack: ScopeStack | None = None,
    external_var_types: dict[str, str] | None = None,
    function_aliases: dict[str, Symbol] | None = None,
    local_aliases: dict[str, Symbol] | None = None,
    own_field_names: frozenset[str] = frozenset(),
    method_to_enclosing_class_id: dict[str, str] | None = None,
    self_methods: dict[str, Symbol] | None = None,
    class_name_counts: dict[str, int] | None = None,
    django_oracle: "_DjangoReceiverOracle | None" = None,
    imports_by_path: dict[str, dict[str, tuple[str, str]]] | None = None,
    receiver_bindings: Mapping[str, list[ast.expr] | None] | None = None,
    module_receiver_bindings: Mapping[str, list[ast.expr] | None] | None = None,
) -> None:
    """Process a single call expression and emit appropriate edges.

    Handles:
    - Direct calls: helper(), ClassName()
    - Self method calls: self.method()
    - Self field method calls: self.field.method() (using field type inference)
    - Module-qualified calls: module.ClassName(), module.func()
    - Variable method calls: stub.method() (using var_types for type inference)

    ``stack`` is the caller's materialized LEGB frame chain:
    bare-name calls resolve through its immediate frame (INV-mofav) before
    ``local_symbols``/imports, then via a last-resort enclosing-scope lookup.

    ``external_var_types`` (WI-fuvuj) maps a local variable name to the
    catalog module string of the I/O object it was constructed from
    (``f = open(p)`` → ``{"f": "file"}``). When a bare ``receiver.method()``
    call's receiver is in this map, the unresolved-edge emit uses a
    module-qualified dst (carrying the inferred module in both the dst id's
    module slot and a structured ``dst_ref``) so io-boundary can classify it.

    ``self_methods`` (WI-kutal) is the OWN-body method table of the class the
    caller's ``self`` denotes (:func:`_self_receiver_class_id`), ``{}`` when
    ``self`` denotes no class. ``self.m()`` resolves only through it.

    ``receiver_bindings`` is the caller function's
    :func:`_receiver_value_bindings` table (the module's for module-level
    code, ``None`` for a class body) and ``module_receiver_bindings`` the
    module's. An untyped
    ``name.m()`` reads them (:func:`_receiver_values`) to say where
    ``name``'s value comes from (:func:`_receiver_value_facts`).
    """
    _edges_before_this_call = len(edges)
    if external_var_types is None:  # pragma: no cover - defensive default
        external_var_types = {}
    if method_to_enclosing_class_id is None:  # pragma: no cover - defensive default
        method_to_enclosing_class_id = {}
    if self_methods is None:  # pragma: no cover - defensive default
        self_methods = {}
    if class_name_counts is None:  # pragma: no cover - defensive default
        class_name_counts = {}
    # INV-dulum: the file-scoped import maps, narrowed ONCE to what is live at
    # this call site. A parameter or local named like an import (``def
    # f(socket): socket.socket(h)``) is a value, not the module, and every
    # consumer below -- the in-repo module-member lookup, the unresolved module
    # emit, the dotted-chain emit, constructor typing, the literal-argument
    # receiver test -- reads these names. Distinct from ``_caller_shadow``
    # below, which folds imports in: that one asks "is this a builtin", this
    # one asks "is the import the binding here".
    _value_shadow = stack.value_shadowed() if stack is not None else frozenset()
    imports = _scope_live(imports, _value_shadow)
    module_imports = _scope_live(module_imports, _value_shadow)

    def _ctor_type_here(call: ast.Call) -> str | None:
        """This call site's import maps, bound to the shared constructor resolver.

        Routing through :func:`_external_constructor_type` rather than re-deciding
        here is what keeps the INV-kipor binding check identical for a chain ROOT
        (``Path(raw).write_text(x)``) and an assignment (``p = Path(raw)``) — the
        two shapes are typed in different scopes and must not drift apart.

        A call the project itself defines (``Order()`` after ``from models import
        Order``) is refused here the way the assignment site refuses it -- there,
        in-repo resolution runs first and only a miss reaches the external
        resolver. Without this, the imported-class rule would hand a PROJECT class
        to the external module slot, where it is not a module.
        """
        if _resolve_call_target(
            call, local_symbols, imports, global_symbols, module_imports, resolver,
            inner_scope=_frame_defs(stack),
        ) is not None:
            return None
        return _external_constructor_type(
            call, imports, module_imports, shadowed=_value_shadow,
        )

    def _owner_class_here(receiver: ast.expr) -> Symbol | None:
        """The project class a call's receiver expression denotes, or ``None``.

        ``A.B`` in ``A.B.make()`` is the class the dotted name walks to
        (:func:`_resolve_dotted_name`), its root resolved in this call's own
        scope: the caller's own local class, else the module-level binding
        unless a parameter, an assignment or an enclosing function's def
        hides it, else an enclosing function's local class, else an import.
        ``self.B`` starts from the body of the class ``self`` denotes and a
        typed local from its class (a nested class is an attribute of the
        instance too). ``A.B()`` in ``A.B().go()`` is the class the inner
        call evaluates to (:func:`_returned_class`), the same answer
        ``b = A.B()`` gives ``b``.
        """
        own_locals = (
            stack.frames[-1].local_names
            if stack is not None and stack.frames else frozenset()
        )
        if isinstance(receiver, ast.Call):
            return _returned_class(
                _resolve_call_target(
                    receiver, local_symbols, imports, global_symbols,
                    module_imports, resolver,
                    inner_scope=_frame_defs(stack),
                    sym_by_path_name=sym_by_path_name, var_types=var_types,
                    shadowed=_value_shadow | own_locals,
                ),
                local_symbols, imports, global_symbols, resolver,
                sym_by_path_name, imports_by_path,
            )
        parts = _dotted_parts(receiver)
        if parts is None:
            return None
        root = parts[0]
        if root == "self":
            found = _walk_dotted_name(
                self_methods.get(parts[1]) if len(parts) > 1 else None, None,
                parts[2:], local_symbols, global_symbols, resolver,
                sym_by_path_name,
            )
        elif root in var_types:
            found = _walk_dotted_name(
                var_types[root], None, parts[1:], local_symbols,
                global_symbols, resolver, sym_by_path_name,
            )
        else:
            root_def = stack.lookup_immediate(root) if stack is not None else None
            if (
                root_def is None
                and root not in _value_shadow
                and root not in own_locals
            ):
                root_def = local_symbols.get(root)
            if root_def is None and stack is not None:
                root_def = stack.lookup_enclosing(root)
            found = _resolve_dotted_name(
                parts, local_symbols, imports, global_symbols, module_imports,
                resolver, sym_by_path_name, root_def,
            )
        return found if found is not None and found.kind == "class" else None

    func = call_node.func
    callee_symbol = None
    # What scoped the choice of ``callee_symbol``, set beside it on every
    # route (``Edge.resolved_by``, WI-hirol).
    _by: str | None = None
    is_instantiation = False
    evidence_type = "ast_call_direct"
    call_meta: dict[str, str] | None = None

    # Case 1: Simple name calls - helper() or ClassName()
    if isinstance(func, ast.Name):
        callee_name = func.id
        # INV-mofav: enclosing-function scope wins over module scope.
        callee_symbol = _lexical_def(callee_name, stack, local_symbols)
        # The caller's function scopes answer first; the module-level
        # bare-name table of this file is the fallback (last writer wins).
        _by = (
            resolved_by.SAME_FILE
            if callee_symbol is local_symbols.get(callee_name)
            else resolved_by.LEXICAL_SCOPE
        )
        # WI-gulot: a module-level `f = g` function alias resolves as a variable;
        # chase it to the aliased function so the call reaches the real body
        # (else it dead-ends at the 0-out-degree variable node).
        _aliased = (
            function_aliases.get(callee_name)
            if callee_symbol is not None
            and callee_symbol.kind == "variable"
            and function_aliases
            else None
        )
        # WI-riloj: a name the caller's body binds once, to a function
        # (``h = g; h()``), holds that function; being local to the whole
        # body, nothing further out answers for it.
        if local_aliases and callee_name in local_aliases:
            _aliased = local_aliases[callee_name]
        if _aliased is not None:
            callee_symbol = _aliased
            # The alias target came from this file's table or, for an
            # imported ``g``, through the import (only those two fill the
            # alias maps).
            _by = (
                resolved_by.SAME_FILE
                if callee_symbol.path == caller_symbol.path
                else resolved_by.IMPORT
            )

        if callee_symbol and callee_symbol.kind == "class":
            is_instantiation = True
        elif not callee_symbol and callee_name in imports:
            module_name, original_name = imports[callee_name]
            callee_symbol = _lookup_symbol_by_module(
                global_symbols, module_name, original_name, resolver=resolver
            )
            _by = resolved_by.IMPORT
            if callee_symbol and callee_symbol.kind == "class":
                is_instantiation = True

        # Last-resort enclosing-scope lookup — resolves a
        # bare call to a helper or a local class defined in a GRANDPARENT (or
        # higher) enclosing function that the flat immediate frame missed. It
        # fires only when nothing above resolved.
        if callee_symbol is None and stack is not None:
            callee_symbol = stack.lookup_enclosing(callee_name)
            is_instantiation = _is_class(callee_symbol)
            _by = resolved_by.LEXICAL_SCOPE

    # Case 2: Attribute calls - self.method(), module.ClassName(), variable.method()
    elif isinstance(func, ast.Attribute):
        attr_name = func.attr
        # A method call is evidence ``ast_call`` with
        # ``meta['call_construct']='method'``, not the parked peer
        # ``ast_call_method`` (WI-nibis; docs/audits/0012).
        evidence_type = "ast_call"
        call_meta = {"call_construct": "method"}

        if isinstance(func.value, ast.Name):
            receiver_name = func.value.id

            # Case 2a: self.method() -- answered from the OWN body of the
            # class ``self`` denotes, found by position (WI-kutal), never from
            # ``local_symbols``, the file-wide bare-name table, where the LAST
            # ``def <attr>`` in the file would answer for every class, and a
            # module-level function would answer too. A miss here is an inherited
            # (or absent) method: it falls to the unresolved edge, whose
            # Site-1 hint hands it to the inherited_calls MRO walk -- the only
            # place that sees the bases, including INV-guviv's external-base
            # gate.
            if receiver_name == "self":
                callee_symbol = self_methods.get(attr_name)
                _by = resolved_by.OWN_TYPE

            # Case 2b: module.ClassName() or module.func()
            elif receiver_name in module_imports:
                module_name = module_imports[receiver_name]
                callee_symbol = _lookup_symbol_by_module(
                    global_symbols, module_name, attr_name, resolver=resolver
                )
                _by = resolved_by.IMPORT
                if callee_symbol and callee_symbol.kind == "class":
                    is_instantiation = True

            # Case 2c: variable.method() - use type inference
            elif receiver_name in var_types:
                # The member of the class's own body, in this file or, through
                # the run-wide index, in the file that declares it.
                callee_symbol = _class_member(
                    var_types[receiver_name], attr_name, local_symbols,
                    sym_by_path_name,
                )
                is_instantiation = _is_class(callee_symbol)
                _by = resolved_by.RECEIVER_TYPE

            # Case 2d: Imported class method calls - Item.model_validate()
            # When Item is imported via "from app.models import Item"
            elif receiver_name in imports:
                module_name, original_name = imports[receiver_name]
                class_symbol = _lookup_symbol_by_module(
                    global_symbols, module_name, original_name, resolver=resolver
                )
                if class_symbol and class_symbol.kind == "class":
                    # Look for ClassName.method (class method/static method),
                    # or a class nested in it (``A.B()`` after
                    # ``from m import A``).
                    if sym_by_path_name is not None:
                        callee_symbol = _class_member(
                            class_symbol, attr_name, {}, sym_by_path_name,
                        )
                        is_instantiation = _is_class(callee_symbol)
                        # The owner class is the one the import binds.
                        _by = resolved_by.IMPORT

                # Case 2e: Imported submodule calls - crud.create_user()
                # When crud is imported via "from app import crud" (crud is a module)
                # and we call crud.create_user(), we need to look up (app.crud, create_user)
                if not callee_symbol:
                    submodule_name = f"{module_name}.{original_name}"
                    callee_symbol = _lookup_symbol_by_module(
                        global_symbols, submodule_name, attr_name, resolver=resolver
                    )
                    _by = resolved_by.IMPORT

        # Case 2f: self.field.method() - call on injected dependency (INV-014)
        # Pattern: self.svc.process() where self.svc was assigned from a typed param
        # or constructor call in __init__. Field types are pre-loaded into var_types as ``self.<field>``.
        elif (
            isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "self"
        ):
            field_name = func.value.attr
            if f"self.{field_name}" in var_types:
                callee_symbol = _class_member(
                    var_types[f"self.{field_name}"], attr_name, local_symbols,
                    sym_by_path_name,
                )
                is_instantiation = _is_class(callee_symbol)
                _by = resolved_by.RECEIVER_TYPE

        # Case 2g: a fully dotted module call -- ``import pkg.sub.deep`` then
        # ``pkg.sub.deep.deep_fn()`` (WI-lovun). ``import pkg.sub.deep`` binds
        # only ``pkg``, so the call site spells the whole path, and the member
        # lives in the module the path names: the same lookup Case 2b makes for
        # ``m.f()`` and Case 2e for ``from pkg.sub import deep; deep.f()``.
        # Without it the call would fall to the WI-zigah emitter below, which
        # is for modules OUTSIDE the tree, and land on a phantom
        # external_symbol while the real function read as uncalled.
        elif isinstance(func.value, ast.Attribute):
            dotted_module = _dotted_module_of_call(func, module_imports, imports)
            if dotted_module is not None:
                callee_symbol = _lookup_symbol_by_module(
                    global_symbols, dotted_module, attr_name, resolver=resolver
                )
                _by = resolved_by.IMPORT
                if callee_symbol and callee_symbol.kind == "class":
                    is_instantiation = True

        # Case 2h: a member reached THROUGH A CLASS that no case above names --
        # ``Outer.Inner()``, ``Outer.Inner.Deep()``, ``Outer.Inner.make()``,
        # ``mod.Outer.Inner()``, and a call on what a call returns:
        # ``Outer.Inner().go()``, ``Client().send()``, ``get_client().send()``.
        # The owner is resolved first (the dotted name walked from its root,
        # or the class the receiver call evaluates to) and the member is then
        # looked up on that class alone. Only an own-body member answers; an
        # inherited one stays with the unresolved edge and the linkers.
        if callee_symbol is None:
            owner = _owner_class_here(func.value)
            if owner is not None:
                member = _class_member(
                    owner, attr_name, local_symbols, sym_by_path_name,
                )
                # ``Local.method()`` on a class named by a bare name keeps its
                # unresolved edge and receiver hint: the inherited-calls
                # linker resolves it, own or inherited, in one place.
                if member is not None and (
                    member.kind == "class"
                    or (
                        member.kind in ("method", "function")
                        and not isinstance(func.value, ast.Name)
                    )
                ):
                    callee_symbol = member
                    is_instantiation = member.kind == "class"
                    # The class a receiver CALL evaluates to is a type
                    # established by its constructor or return type; a dotted
                    # owner (``Outer.Inner``) is one the call site names.
                    _by = (
                        resolved_by.RECEIVER_TYPE
                        if isinstance(func.value, ast.Call)
                        else resolved_by.QUALIFIED
                    )

    # Emit edge if we resolved the callee
    if callee_symbol:
        if is_instantiation:
            edges.append(Edge.create(
                src=caller_symbol.id,
                dst=callee_symbol.id,
                edge_type="instantiates",
                line=call_node.lineno,
                evidence_type="ast_new",
                origin=PASS_ID,
                origin_run_id=run_id,
                resolved_by=_by,
            ))
        else:
            edges.append(Edge.create(
                src=caller_symbol.id,
                dst=callee_symbol.id,
                edge_type="calls",
                line=call_node.lineno,
                evidence_type=evidence_type,
                meta=call_meta,
                origin=PASS_ID,
                origin_run_id=run_id,
                resolved_by=_by,
            ))
    else:
        # Emit unresolved edge for attribute calls with known module context
        # This enables cross-language linking and makes the graph more complete
        func = call_node.func
        # Computed once here (WI-hiziz): the caller's scope-local names + decorator
        # names are the shared INV-fahub guard inputs for BOTH the Site-1
        # self.method() branch and the Site-3 self.field.method() branch below.
        _caller_locals = (
            stack.frames[-1].local_names
            if stack is not None and stack.frames
            else frozenset()
        )
        # INV-foluz: the LEGB shadow, which is `_caller_locals` UNIONED OVER
        # EVERY ENCLOSING FRAME. `ScopeStack.frames` is the materialized chain
        # outermost-first, so this is the same fact `_enclosing_shadow`
        # (INV-fahub / WI-luhah) computes for the module-attr path,
        # taken from the structure `_process_call` already receives rather than
        # recomputed — one fact, one home.
        #
        # WHY THE IMMEDIATE FRAME IS NOT ENOUGH. A decorator's nested `wrapper`
        # calls `function(request, *args, **kw)` where `function` is a
        # PARAMETER OF THE ENCLOSING `decorator`; a nested event processor
        # calls `weak_request()`, a parameter of its enclosing factory. Neither
        # name is in the calling function's OWN frame, so an immediate-frame
        # guard would admit both, and a closure-captured `open` or `input`
        # would mint a FABRICATED BUILTIN — the same defect as the
        # `StreamWriter` case the arm below guards, reached by a different
        # route. A binding is a binding however written.
        _caller_shadow = (
            frozenset().union(*(f.local_names for f in stack.frames))
            if stack is not None and stack.frames
            else frozenset()
        )

        def _builtin_rebound(name: str) -> bool:
            """Is the builtin ``name`` rebound here (a local of any enclosing
            frame, an import, a module-level definition)?"""
            return name in _caller_shadow or name in imports or name in local_symbols

        _caller_decos = {
            d.get("name")
            for d in (caller_symbol.meta or {}).get("decorators", [])
            if isinstance(d, dict)
        }
        # WI-sozoj: Django ORM Manager/QuerySet query dispatch —
        # ``<Model>.objects.<method>()``. The ``.objects`` attribute is Django's
        # Manager-descriptor convention: a near-unique, type-verifying marker
        # (a bare ``.filter()``/``.get()`` collides with dict/cache methods, but
        # ``<x>.objects.filter()`` does not). Emit a ``django.db.models``
        # module-qualified dst so io-boundary's module-filter path (never the
        # short-name gate) classifies each method db_read/db_write via
        # python.yaml. Bounded to the closed ORM method set, so a stray
        # non-Django ``.objects.x()`` stays invisible. This branch heads the
        # chain, so a chained receiver (``func.value`` is itself an
        # ``ast.Attribute``) on the marker gets this module-qualified edge
        # rather than the ``external`` chain placeholder a later branch emits.
        #
        # WI-gulaz: the same emission at the relation index's managers --
        # ``order.payments.create(...)``, ``event.sponsors.add(s)``,
        # ``Checkin.all.filter(...)`` -- through the one manager-root
        # predicate the chain rule uses, so a root that types its chain also
        # emits. A RELATED manager additionally takes its own write surface
        # (``add`` / ``remove`` / ``clear`` / ``set``); ``.objects`` and a
        # class-level manager do not, since a Manager has no ``add``.
        _manager_root_here = (
            django_oracle.manager_root if django_oracle is not None else None
        )
        # Bound SEPARATELY rather than by widening ``_manager_root_here``: that
        # name is also handed to ``_receiver_type`` below, which wants the kind.
        _manager_prov_here = (
            django_oracle.manager_root_provenance if django_oracle is not None else None
        )
        _root_kind: str | None = None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Attribute):
            if func.value.attr == "objects":
                _root_kind = "objects"
            elif _manager_root_here is not None:
                _root_kind = _manager_root_here(func.value)
        if (
            isinstance(func, ast.Attribute)
            and _root_kind is not None
            and (
                func.attr in DJANGO_ORM_MANAGER_METHODS
                or (
                    _root_kind == "related"
                    and func.attr in DJANGO_RELATED_MANAGER_WRITE_METHODS
                )
            )
        ):
            edges.append(_call_stub(
                caller_symbol, func.attr, call_node.lineno, run_id,
                module=DJANGO_ORM_MODULE, call_construct="method",
                meta={
                    "framework_dispatch": "django_orm",
                    "resolution_quality": _orm_resolution_quality(
                        func.value, _manager_prov_here,
                    ),
                },
            ))
        elif (
            isinstance(func, ast.Attribute)
            and func.attr in DJANGO_ORM_INSTANCE_WRITE_METHODS
            and _is_super_call(func.value)
            and django_oracle is not None
            and django_oracle.super_write_owner(func.attr) is not None
        ):
            # ``super().save()`` / ``super().delete()`` inside a Django model is
            # THE ORM WRITE, and when a model overrides ``save`` it is where the
            # write actually is (WI-sihoh): an ``x.save()`` site on such a model
            # resolves to the project's own method, which is not an I/O
            # primitive at all, and the override then calls ``super().save()``. Without this
            # branch that call would reach this function's last branch and emit
            # the bare ``external`` placeholder, hiding the write chokepoint of
            # the whole codebase: a false NEGATIVE on a write primitive, which
            # auto-derives a taint sink. Putting that sink inside a model method
            # is sound because the ADR-0017 walk does not cross
            # ``dispatches_to`` out of a type node (INV-putug).
            #
            # ``super()`` is not a ``func.value`` Name, so it never reaches
            # the receiver-typing branches below; the enclosing class comes from
            # the oracle, which holds the lexical class for this block.
            # ``super_write_owner`` refuses when a PROJECT BASE defines the
            # method -- there the call lands on that base's override and the
            # write is typed at ITS ``super()`` call instead, so one logical
            # write is counted once.
            edges.append(_call_stub(
                caller_symbol, func.attr, call_node.lineno, run_id,
                module=DJANGO_ORM_MODULE, call_construct="method",
                meta={
                    "framework_dispatch": "django_orm",
                    "resolution_quality": "type_inferred",
                },
            ))
        elif (
            isinstance(func, ast.Attribute)
            and not isinstance(func.value, ast.Name)
            and _receiver_type(
                func.value, external_var_types, _ctor_type_here, _manager_root_here,
            ) is not None
        ):
            # An INLINE expression receiver — ``(d / "f").write_text(x)``,
            # ``d.joinpath("f").write_text(x)`` (WI-zilag). The typed-emit branch
            # below is gated on a bare ``ast.Name`` receiver, so an expression
            # receiver needs this branch. Same resolver, so the allowlist and the
            # exact-string type comparison apply identically — an expression receiver
            # is not a back door around either.
            #
            # The CONSTRUCTOR ROOT — ``Path(raw).write_text(x)``, ``open(p,"w")
            # .write(x)`` — arrives here too, via ``_receiver_type``, so the I/O
            # written inline is typed exactly as its assigned form is. Passing
            # ``_ctor_type_here`` gives the root its binding check,
            # so a local ``class Path`` and a ``from decoy_lib import Path`` are
            # refused here exactly as they are at an assignment. Call-result roots
            # of genuinely unknown type get no edge from this branch: an untyped
            # edge for them moves no findings.
            ext_module = _receiver_type(
                func.value, external_var_types, _ctor_type_here, _manager_root_here,
            )
            _inline_meta = {
                # Only an ORM slot can have been filled from an accessor
                # NAME; every other module here came from a typed root, and
                # asking otherwise would stamp a Django provenance on a
                # pathlib receiver.
                "resolution_quality": (
                    _orm_resolution_quality(func.value, _manager_prov_here)
                    if ext_module == DJANGO_ORM_MODULE else "type_inferred"
                ),
            }
            # WI-himim: a member stream (``proc.stdout``) carries its factory's medium.
            _dotted_recv = _dotted_receiver_name(func.value)
            if _dotted_recv is not None and _medium_key(_dotted_recv) in external_var_types:
                _inline_meta["io_target_kind"] = external_var_types[_medium_key(_dotted_recv)]
            edges.append(_call_stub(
                caller_symbol, func.attr, call_node.lineno, run_id,
                module=ext_module or "", call_construct="method",
                meta=_inline_meta,
            ))
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            receiver_name = func.value.id
            attr_name = func.attr

            # Case: module.func() where module is imported but func not found
            if receiver_name in module_imports:
                # WI-jubag (instantiates half): module.ClassName() where the member
                # is PascalCase is an external construction (argparse.ArgumentParser,
                # …) — type it ``instantiates`` (``ast_new``, no call_construct meta);
                # snake_case module functions (os.getcwd) stay ``calls``. The
                # module the call names is the ``qualifier`` as written: the
                # shared pass reads the file's table for it (ADR-0064).
                _is_ctor = attr_name[:1].isupper()
                edges.append(_call_stub(
                    caller_symbol, attr_name, call_node.lineno, run_id,
                    module=module_imports[receiver_name],
                    call_construct=None if _is_ctor else "method",
                    instantiates=_is_ctor, qualifier=receiver_name,
                ))
            # Case: imported_name.method() where imported_name not resolved
            #
            # WI-hotug: the ``receiver_name not in _caller_locals`` guard is
            # LOAD-BEARING (INV-fahub — mirrors the sibling terminal-else
            # ``elif receiver_name not in _caller_locals`` below and
            # ``_emit_variable_refs``). ``imports`` is the FILE-level from-import
            # map, NOT scope-narrowed, so a function PARAMETER or LOCAL rebind that
            # shadows a same-named imported constant (``def h(settings): ...`` over
            # ``from x import settings``; ``CONFIG = raw`` over
            # ``from x import CONFIG``) would otherwise enter this branch and mint
            # a confidently-wrong RESOLVED ``references``→the-module-constant edge
            # (the receiver is the local, not the import — an under-determined
            # bind). Excluding a bound local routes it to the honest generic
            # ``python:external:0-0:<attr>:unresolved`` terminal else.
            elif receiver_name in imports and receiver_name not in _caller_locals:
                module_name, original_name = imports[receiver_name]
                # WI-hotug (CASE B / INV-nuzas): the receiver may be an in-tree
                # module-level VARIABLE imported via ``from x import CONST`` (a
                # dict/list/regex/cache/instance constant) with a BUILTIN method
                # call on it (``CONST.items()/.get()/.match()``). ``.items`` etc.
                # are builtins with no in-tree target, but the RECEIVER is a real
                # first-party symbol — emit a ``references`` edge to the in-tree
                # variable (the caller USES the constant) rather than minting a
                # workspace-prefixed phantom ``external_symbol`` (the INV-nuzas
                # acceptance-property violation). The lookup is import-anchored on
                # the concrete ``(module, original_name)`` binding with
                # ``allow_ambiguous=False`` (biases to unresolved on a same-name
                # collision — INV-fahub); a class receiver (handled by Case 2d
                # above), a submodule receiver, or a None/external lookup all fall
                # through to the unchanged phantom-external emit below.
                _recv_var = _lookup_symbol_by_module(
                    global_symbols, module_name, original_name, resolver=resolver
                )
                if _recv_var is not None and _recv_var.kind == "variable":
                    edges.append(Edge.create(
                        src=caller_symbol.id,
                        dst=_recv_var.id,
                        edge_type="references",
                        line=call_node.lineno,
                        evidence_type="ast_name_read",
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))
                else:
                    # WI-sugom / WI-torin: the imported name is the OWNER, so
                    # it joins the module slot (ADR-0051: the slot names the
                    # owner path). ``from urllib import request`` then
                    # ``request.urlopen(u)`` is module ``urllib.request``, name
                    # ``urlopen``, which is what ``import urllib.request``
                    # already emits. Whether ``X`` is a submodule, a class
                    # (``Path.cwd``) or an object does not matter: ``P.X`` is
                    # where it is reachable either way. Splitting it as
                    # ``urllib`` + ``request.urlopen`` would match no row, and
                    # the coverage gate would then vouch for the call on
                    # ``urllib``'s grant, which does not cover
                    # ``urllib.request``: a clean verdict over a real network
                    # send.
                    # The owner as written is the ``qualifier``: the shared
                    # pass reads which module or class the file's table binds
                    # to it.
                    edges.append(_call_stub(
                        caller_symbol, attr_name, call_node.lineno, run_id,
                        module=f"{module_name}.{original_name}",
                        call_construct="method", qualifier=receiver_name,
                    ))
            # WI-fuvuj: local_var.method() where the receiver was typed by a
            # known I/O constructor (``f = open(p)`` / ``s = socket.socket()``,
            # incl. the ``with ... as`` form). Emit a MODULE-QUALIFIED dst so
            # io-boundary's catalog can disambiguate the method (e.g. file
            # .read() → fs_read, socket.socket.send() → net_send) via the
            # module-filter path — bypassing the ambiguous_names suppression
            # that protects UNtyped receivers. The module is carried in BOTH
            # the dst id's module slot AND the dst_ref because the io-boundary
            # CLI consumer drops dst_ref on serialize/reload and falls back to
            # parsing the dst id.
            elif receiver_name in external_var_types:
                _typed_meta = {"resolution_quality": "type_inferred"}
                _medium = external_var_types.get(_medium_key(receiver_name))
                if _medium is not None:
                    _typed_meta["io_target_kind"] = _medium  # WI-himim
                edges.append(_call_stub(
                    caller_symbol, attr_name, call_node.lineno, run_id,
                    module=external_var_types[receiver_name],
                    call_construct="method", meta=_typed_meta,
                ))
            # Case: local_var.method() where type cannot be inferred.
            # Emit unresolved edge using the attribute name so that IO
            # boundary analysis and taint-flow analysis can detect it.
            # Lower confidence since we don't know the receiver type.
            else:
                _stub_module = "external"
                # resolution_quality is NOT stamped here — it is derived AFTER
                # the hint chain below from whether a receiver type/hint was
                # actually established (WI-javus). Stamping ``type_inferred``
                # unconditionally would label this give-up branch a success.
                # The facts of the shared pass (``enclosing_class``,
                # ``receiver_type_hint``) go to ``make_unresolved_edge``; the
                # analyzer's own keys ride beside them.
                _site_facts: dict[str, str] = {}
                unresolved_meta: dict[str, object] = {}
                # When the receiver's type is GENUINELY
                # inferred, stamp a receiver_type_hint so the inherited_calls
                # linker's strict INV-fahub Site-2 mode can resolve the method
                # on the concrete type. Two inferred sources: a var_types-tracked
                # variable (param annotation / constructor / return-type), whose
                # method Case 2c could not resolve directly (inherited, or a
                # cross-file miss in single-file analysis); or a bare LOCAL class
                # name used as a receiver (``Foo.bar()`` — a static/classmethod
                # call py.py has no direct case for). The edge STAYS
                # is_resolved=False with an unchanged dst — the linker is the
                # sole minter of the resolved edge (taint-safe by construction).
                # An untyped / duck receiver gets NO hint: INV-fahub mandates
                # biasing to unresolved rather than binding to an arbitrary
                # same-named internal def (WI-noham).
                #
                # SCOPE GUARD (INV-fahub): the local-class branch reads the
                # FILE-GLOBAL ``local_symbols`` (symbol_by_name), so a bare-name
                # receiver that is a function-LOCAL binding (param or assignment)
                # shadowing a module-level class would otherwise resolve to that
                # class — an under-determined receiver. We suppress the hint when
                # ``receiver_name`` is bound in the caller's own scope (the same
                # shadow signal ``_emit_variable_refs`` consults), using the
                # already-materialized LEGB frame's ``local_names``. The
                # var_types branch needs no such guard: var_types is built
                # per-function, so it is already scope-local.
                # Site 1 (WI-hiziz): a bare ``self.method()`` call that
                # Case 2a could not resolve in-file is a cross-file INHERITED
                # method (or an absent one). Stamp the DIRECT enclosing class
                # short name so the inherited_calls linker's Site-1 resolver
                # walks the method up the class's C3 MRO. This is the LEADING branch of a mutually-exclusive elif
                # chain — it dispatches to Site-1 (enclosing_class), never Site-2
                # (receiver_type_hint, which _try_resolve checks first). Guards,
                # each load-bearing:
                #   * ``kind == "method"`` — crash guard: guarantees a dotted
                #     qualified_name so ``split(".")[-2]`` cannot IndexError (a
                #     module-level fn named-param ``self``, or a nested function,
                #     is kind "function", where the class is unrecoverable).
                #   * ``receiver_name not in var_types`` — an EXPLICIT ``self: T``
                #     annotation is a deliberate static-type declaration whose
                #     methods may live OFF the enclosing class's MRO (the mixin/
                #     host idiom). It must route to Site-2 on ``T`` (the
                #     ``var_types`` elif below), not Site-1 on the enclosing class — else a legit edge
                #     is lost, or (namesake case) a confidently-wrong 0.90 edge is
                #     minted. Only an UNANNOTATED ``self`` (not in var_types) is
                #     lexically the enclosing class.
                #   * ``"self" in _caller_locals`` — ``self`` must be a bound
                #     local (param), excluding a classmethod that references
                #     ``self`` (``self`` undefined; its param is ``cls``) and a
                #     @staticmethod with no ``self`` param.
                #   * ``"staticmethod" not in _caller_decos`` — a @staticmethod
                #     that DOES declare a ``self`` param (anti-pattern) passes the
                #     locals gate, but its ``self`` is an arbitrary argument, not
                #     an instance of the enclosing class — an under-determined
                #     receiver that INV-fahub requires biasing to unresolved.
                # enclosing_class ONLY — taint-safe (is_resolved stays False, dst
                # unchanged, the linker is the sole minter).
                if (
                    receiver_name == "self"
                    and caller_symbol.kind == "method"
                    and receiver_name not in var_types
                    and "self" in _caller_locals
                    and "staticmethod" not in _caller_decos
                ):
                    _site_facts["enclosing_class"] = (
                        caller_symbol.qualified_name.split(".")[-2]
                    )
                    # WI-supat: stamp the AUTHORITATIVE enclosing class id
                    # (the lexical method->class map, clobber-immune) so the
                    # linker resolves a same-short-name / cross-language namesake
                    # precisely instead of biasing to unresolved.
                    _encl_id = method_to_enclosing_class_id.get(caller_symbol.id)
                    if _encl_id is not None:
                        unresolved_meta["enclosing_class_id"] = _encl_id
                elif receiver_name in var_types and not _import_shadowed(
                    var_types[receiver_name], imports, module_imports, local_symbols,
                ):
                    _rt = var_types[receiver_name]
                    _site_facts["receiver_type_hint"] = _rt.name
                    # WI-supat: stamp the concrete receiver-type id only when
                    # it is trustworthy (file-unique short name AND not shadowed by
                    # a same-name import); else omit and fall back to name+guard.
                    if _receiver_type_id_trustworthy(
                        _rt, class_name_counts, imports, module_imports,
                        local_symbols,
                    ):
                        unresolved_meta["receiver_type_id"] = _rt.id
                elif receiver_name not in _caller_locals:
                    _recv_sym = _lexical_def(receiver_name, stack, local_symbols)
                    if _recv_sym is not None and _recv_sym.kind == "class":
                        _site_facts["receiver_type_hint"] = receiver_name
                        if _receiver_type_id_trustworthy(
                            _recv_sym, class_name_counts, imports,
                            module_imports, local_symbols,
                        ):
                            unresolved_meta["receiver_type_id"] = _recv_sym.id
                # WI-javus: stamp resolution_quality='type_inferred' ONLY when the
                # hint chain above actually established a receiver type — ``self``
                # (enclosing_class), an annotated/constructed var or a bare local
                # class (receiver_type_hint). The give-up fall-through (an untyped /
                # duck receiver, INV-fahub-biased to unresolved) established none, so
                # it carries NO resolution_quality: the field names the resolution
                # pathway (spec §903 / MetaKeySpec), and here there was none.
                if _site_facts:
                    unresolved_meta["resolution_quality"] = "type_inferred"
                elif _bound := _receiver_values(
                    receiver_name, receiver_bindings, module_receiver_bindings,
                    _caller_shadow,
                ):
                    # WI-sisam: no type, but the caller's own code may say
                    # where the value comes from (``out = []``,
                    # ``x = other_lib.make()``). Every binding is read, or none.
                    unresolved_meta.update(
                        _receiver_value_facts(_bound, _builtin_rebound),
                    )
                # WI-sozoj: a ``self.save()``/``self.delete()`` on a django
                # model instance is an ORM instance write — re-key the dst to
                # ``django.db.models`` so io-boundary classifies it db_write.
                # The receiver is ``self`` or ANY receiver the relation index
                # can resolve to a model instance (a local bound from a manager
                # or a constructor, an annotated parameter), and the model test
                # is the index's repo-wide lineage, not only a DIRECT dotted
                # base (WI-gamas). It fires on the UNRESOLVED
                # branch only, so a project-defined ``save`` still wins its
                # first-party edge and is never re-keyed. The fallback path
                # reads only the ``enclosing_class`` the self-branch stamped
                # (present exclusively for the ``self`` receiver, and only when
                # the method stayed unresolved) and leaves that INV-fahub /
                # WI-noham / WI-supat receiver-hint chain untouched, so a
                # non-Django class's edge is unaffected. The
                # module-qualified dst_ref survives serialization for the
                # io-boundary CLI consumer (which reparses the dst id).
                # And NOT when the model's project lineage overrides the
                # method. Case 2a answers only from the class's own body
                # (WI-kutal), so an inherited override reaches this branch, and
                # re-keying it would count one logical write twice (the
                # override's own ``super()`` call carries it, WI-sihoh).
                if (
                    attr_name in DJANGO_ORM_INSTANCE_WRITE_METHODS
                    and _is_django_model_instance(
                        func.value,
                        django_oracle,
                        # The class's registry key (``A.B`` for a nested
                        # model), not its short name: the fallback reads the
                        # file registry.
                        caller_symbol.qualified_name.rsplit(".", 1)[0]
                        if "enclosing_class" in _site_facts
                        and caller_symbol.qualified_name
                        else None,
                        local_symbols,
                    )
                    and not _django_lineage_overrides(
                        func.value, attr_name, django_oracle,
                    )
                ):
                    _stub_module = DJANGO_ORM_MODULE
                    unresolved_meta["framework_dispatch"] = "django_orm"
                edges.append(_call_stub(
                    caller_symbol, attr_name, call_node.lineno, run_id,
                    module=_stub_module, call_construct="method",
                    receiver_type_hint=_site_facts.get("receiver_type_hint"),
                    enclosing_class=_site_facts.get("enclosing_class"),
                    meta=unresolved_meta,
                ))
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "self"
        ):
            # WI-hiziz (Site 3): self.field.method() that Case 2f could not
            # resolve. An INHERITED field lives in class_field_types[parent] and
            # is never merged into this method's var_types (only the class's OWN
            # fields are), so it misses Case 2f and lands here. Stamp
            # inherited_field_receiver + enclosing_class so the inherited_calls
            # Site-3 resolver walks the enclosing class's PARENTS for the field's
            # type and resolves the method there (a receiver_type bind at 0.80).
            # Taint-safe: is_resolved stays False, dst is an unchanged external
            # unresolved id, the linker is the sole minter. Guards mirror the
            # Site-1 branch (each load-bearing): kind=="method" (dotted
            # qualified_name for split('.')[-2]); "self" not in var_types (an
            # annotated ``def m(self: T)`` binds self to T, whose fields differ
            # from the LEXICAL enclosing class — route away); "self" in
            # _caller_locals (excludes a classmethod referencing self);
            # "staticmethod" not in _caller_decos (a staticmethod's declared self
            # is under-determined); and the OWN-field exclusion the linker's
            # parent-only walk assumes — ``self.<field> not in var_types`` (typed
            # own fields) AND ``field_name not in own_field_names`` (EVERY
            # __init__ self.X target, incl. an untyped/factory ``self.f =
            # make_conn()`` that var_types misses). An own field is never
            # inherited, so this blocks the shadow FP where the child re-declares
            # a parent field name with a different type.
            #
            # That own-field exclusion gates the STAMP, never the EMIT
            # (INV-jujoh). Case 2f resolves an own field only when
            # ``class_field_types`` carries its type, and that map is
            # Symbol-valued, so by construction it can hold only an IN-REPO
            # class; declining the emit too would leave the call with NO EDGE
            # AT ALL. Silence is upstream of every honesty mechanism: nothing
            # for the ``untyped_receiver`` caveat to name, nothing for the
            # uncovered-module gate to disclose, nothing for taint to walk --
            # a ``net_send`` claim over ``self.sock.sendall(payload)`` would
            # come back a bare ``confirmed``. So an own field takes the same
            # placeholder edge WITHOUT ``inherited_field_receiver``.
            # Withholding the stamp is the whole safety argument -- the stamp
            # routes to ``inherited_calls``, whose walk is over PARENT classes,
            # a premise that is false for an own field. Stamping it would ship
            # exactly the shadow FP the exclusion exists to prevent.
            field_name = func.value.attr
            method_name = func.attr
            _orm_ref = _django_orm_attribute_write(func, django_oracle)
            if _orm_ref is not None:
                # WI-kufok: a typed relation or fixture field's write. Carries
                # no ``inherited_field_receiver``: the ORM row is the answer,
                # and that stamp would route the call to the parent-field walk.
                edges.append(_call_stub(
                    caller_symbol, method_name, call_node.lineno, run_id,
                    module=DJANGO_ORM_MODULE, dst_ref=_orm_ref,
                    call_construct="method",
                    meta={
                        "framework_dispatch": "django_orm",
                        "resolution_quality": "type_inferred",
                    },
                ))
            elif (
                caller_symbol.kind == "method"
                and "self" not in var_types
                and "self" in _caller_locals
                and "staticmethod" not in _caller_decos
                and f"self.{field_name}" not in var_types
            ):
                _site3_meta: dict[str, str] = {}
                _inherited_field: str | None = None
                _site3_class: str | None = None
                if field_name not in own_field_names:
                    _inherited_field = field_name
                    _site3_class = caller_symbol.qualified_name.split(".")[-2]
                    # WI-supat: the authoritative enclosing-class id (same
                    # contract as Site-1) lets the linker start the parent-field
                    # walk from exactly the caller's lexical class, skipping the
                    # enclosing ambiguity guard on a same-short-name collision.
                    _encl_id = method_to_enclosing_class_id.get(caller_symbol.id)
                    if _encl_id is not None:
                        _site3_meta["enclosing_class_id"] = _encl_id
                # A TYPED own field does not arrive here: the one receiver-type
                # predicate answers ``self.<field>`` from its dotted key
                # (INV-mumov), so the inline-receiver branch above emits it with
                # the module in
                # both the dst id and ``dst_ref``, exactly as it emits
                # ``svc.conn.execute()`` for a caller in another file -- one
                # answer, one emitter. What reaches this branch is the give-up
                # shape, an inherited field or an own field the class never
                # typed, and per WI-javus it keeps saying nothing was inferred,
                # because that is what happened.
                edges.append(_call_stub(
                    caller_symbol, method_name, call_node.lineno, run_id,
                    call_construct="method",
                    inherited_field_receiver=_inherited_field,
                    enclosing_class=_site3_class, meta=_site3_meta,
                ))
        elif isinstance(func, ast.Attribute):
            # WI-zigah: multi-segment chain like `urllib.request.urlopen(x)`
            # where func.value is itself an Attribute. Walk back to the root
            # Name, look it up in module_imports, and emit a qualified
            # unresolved edge so io-boundaries and taint-flow can match
            # dotted-submodule stdlib primitives.
            chain = _unwind_attribute_chain(func)
            if chain is None:
                # A chain rooted at something other than a Name --
                # ``items[i].startswith(x)`` (Subscript), ``f().x.y()`` (Call),
                # ``(a + b).c()`` (BinOp) -- whose type the inline-receiver
                # branch above could not establish (INV-luhug).
                # ``_unwind_attribute_chain`` returns ``None`` for the
                # RESOLUTION path (such receivers "would be misresolved if we
                # pretended" they were import-qualified), but that is no
                # argument for emitting NOTHING: the sibling branch below emits
                # the ``external`` placeholder for exactly the "receiver type
                # genuinely unknown" case. The ADR-0017 section 3a walk
                # distinguishes no-edge from untyped-edge: a call with no edge
                # has no ``callees_at`` entry, so the walk would record an
                # ESCAPE where a section 4 summary could have accounted for the
                # step (INV-busis). Same placeholder, same stamp; an untyped
                # placeholder still reaches no catalogue row, so this is walk
                # coverage, not recall.
                #
                # When the receiver is a call whose result's class IS known
                # (``A.B().inherited()``, Case 2h found no own-body member),
                # the edge carries that class as its receiver hint, the way
                # the assigned form ``b = A.B(); b.inherited()`` does, so the
                # inherited-calls linker walks the MRO from it.
                #
                # ``super().m()`` (and ``super(C, self).m()`` written in ``C``)
                # is a call on the enclosing class's PARENTS: it goes out with
                # the enclosing class and ``super_receiver``, and the
                # inherited-calls linker starts its walk above that class.
                _rooted_meta: dict[str, object] = {}
                _rooted_hint: str | None = None
                _super_class = _super_call_class(
                    func.value, caller_symbol, _caller_locals, _caller_decos,
                )
                _inline_owner = (
                    _owner_class_here(func.value) if _super_class is None else None
                )
                if _inline_owner is not None and not _import_shadowed(
                    _inline_owner, imports, module_imports, local_symbols,
                ):
                    _rooted_hint = _inline_owner.name
                    if _receiver_type_id_trustworthy(
                        _inline_owner, class_name_counts, imports,
                        module_imports, local_symbols,
                    ):
                        _rooted_meta["receiver_type_id"] = _inline_owner.id
                    _rooted_meta["resolution_quality"] = "type_inferred"
                elif _super_class is not None:
                    _encl_id = method_to_enclosing_class_id.get(caller_symbol.id)
                    if _encl_id is not None:
                        _rooted_meta["enclosing_class_id"] = _encl_id
                else:
                    # WI-sisam: an untyped receiver written as a literal
                    # (``f"{v:,}".replace``) or as a call's result
                    # (``F.col(c).max()``) says where its value comes from.
                    _rooted_meta.update(
                        _receiver_value_facts([func.value], _builtin_rebound),
                    )
                edges.append(_call_stub(
                    caller_symbol, func.attr, call_node.lineno, run_id,
                    call_construct="method", receiver_type_hint=_rooted_hint,
                    enclosing_class=_super_class,
                    super_receiver=_super_class is not None,
                    meta=_rooted_meta,
                ))
            else:
                root_name_node, chain_attrs = chain
                root_name = root_name_node.id
                # WI-lovun: ``pkg.REGISTRY.get()`` -- the receiver is an
                # in-tree module CONSTANT and ``.get`` a builtin on it. The
                # from-import spelling (``from pkg import REGISTRY;
                # REGISTRY.get()``) answers with a ``references`` edge to the
                # variable and no stub (WI-hotug CASE B); the dotted spelling
                # takes the same answer instead of minting
                # ``python:pkg.REGISTRY:0-0:get``, a module that does not exist.
                # WI-gabak: a root bound by ``from flask import request`` is
                # an OBJECT the module exports, and ``request.args.get()`` is
                # a chain on it exactly as ``flask.request.args.get()`` is
                # under ``import flask``; the catalogue keys both by the
                # receiver's import-anchored path (``flask.request.args``),
                # the way it keys ``os.environ``. Reading only
                # ``module_imports`` would send the from-import spelling -- the
                # one every Flask handler uses -- to the ``external``
                # placeholder, so no ``flask.request.*`` row could ever match
                # and the request could never be an ``untrusted_input``
                # source. An in-tree binding is refused the path (see
                # ``_from_import_receiver_path``); the maps are
                # scope-narrowed, so a parameter named ``request`` is a value
                # and keeps the placeholder (INV-dulum).
                _root_path = module_imports.get(root_name)
                if _root_path is None:
                    _root_path = _from_import_receiver_path(
                        root_name, imports, global_symbols, resolver,
                    )
                # The constant check reads ANY binding (it answers only for an
                # in-tree variable, ``from pkg.sub import core;
                # core.CONSTANTS.values()``); the slot below reads only a path
                # outside the tree.
                _const_receiver = _dotted_receiver_constant(
                    chain_attrs, _import_binding_for(root_name, imports, module_imports),
                    global_symbols, resolver,
                )
                if _const_receiver is not None:
                    edges.append(Edge.create(
                        src=caller_symbol.id,
                        dst=_const_receiver.id,
                        edge_type="references",
                        line=call_node.lineno,
                        evidence_type="ast_name_read",
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))
                elif _root_path is not None and len(chain_attrs) >= 2:
                    # The owner as written (``root.a`` of ``root.a.m()``) is
                    # the ``qualifier``: the shared pass looks it up whole in
                    # the file's table.
                    edges.append(_call_stub(
                        caller_symbol, chain_attrs[-1], call_node.lineno, run_id,
                        module=_root_path + "." + ".".join(chain_attrs[:-1]),
                        qualifier=".".join([root_name, *chain_attrs[:-1]]),
                    ))
                else:
                    # A chain whose root is NOT an imported module —
                    # `event.organizer.issued_gift_cards.create(...)`, rooted at
                    # a local — emits the same `external`-module edge the
                    # single-attribute form `obj.bar()` does, so IO boundary
                    # analysis and taint-flow can match it (INV-mumov, WI-fuvuj);
                    # chain depth is no reason to differ.
                    #
                    # EMITTING NOTHING WOULD COST TWICE. A function whose sink
                    # calls are all chain-shaped would have no sink edge, never
                    # be considered, and its flow never be reported — a false
                    # negative. And the same absence would keep the call out of
                    # `callees_at`, so the §3a walk could not ask whether the
                    # callee consumes the value and would record an ESCAPE
                    # instead (INV-busis).
                    #
                    # `external` rather than a synthesised module path: the
                    # receiver's type is genuinely unknown here, and inventing
                    # `event.organizer.issued_gift_cards` as a module would
                    # assert a module that does not exist and could collide
                    # with a catalogued entry of the same shape. `external` is
                    # the placeholder the matcher already degrades on.
                    #
                    # Placed in the `else` of the module-import branch so the
                    # class-rooted Django marker, which runs earlier and emits a
                    # module-qualified `django.db.models` edge, keeps winning —
                    # pinned by its own test.
                    callee = chain_attrs[-1]
                    # Before settling for the untyped placeholder, try
                    # the chain's INTERMEDIATE hops. When the root is a typed
                    # local (``ts = TrackerSet()``) and each intervening member
                    # declares a return type that resolves to a project class,
                    # the receiver of the final call IS known — ``ts.workspace``
                    # is a ``Store`` — and the linker should filter on it (WI-fikoh) rather
                    # than pick ``TrackerSet.add`` by line proximity. A failed
                    # walk returns None and the plain placeholder is emitted.
                    chain_meta: dict[str, str] = {}
                    chain_hint: str | None = None
                    chain_cls = (
                        _chain_receiver_class_from_return_types(
                            chain_attrs, var_types[root_name], local_symbols,
                            imports, global_symbols, resolver, sym_by_path_name,
                            imports_by_path,
                        )
                        if root_name in var_types and len(chain_attrs) >= 2
                        else None
                    )
                    # ``A.B.inherited()``: the receiver is a class reached
                    # through its owner, and Case 2h found the member in no
                    # body of its own.
                    if chain_cls is None:
                        chain_cls = _owner_class_here(func.value)
                    if chain_cls is not None and not _import_shadowed(
                        chain_cls, imports, module_imports, local_symbols,
                    ):
                        chain_hint = chain_cls.name
                        # WI-supat: the concrete id only when it is safe —
                        # same gate as the one-hop branch, not a looser one.
                        if _receiver_type_id_trustworthy(
                            chain_cls, class_name_counts, imports,
                            module_imports, local_symbols,
                        ):
                            chain_meta["receiver_type_id"] = chain_cls.id
                        chain_meta["resolution_quality"] = "type_inferred"
                    # WI-kufok: ``pos.order.delete()`` off a typed local is the
                    # ORM write, whatever the return-type walk found.
                    _chain_module = "external"
                    _orm_ref = _django_orm_attribute_write(func, django_oracle)
                    if _orm_ref is not None:
                        _chain_module = DJANGO_ORM_MODULE
                        chain_hint = None
                        chain_meta = {
                            "framework_dispatch": "django_orm",
                            "resolution_quality": "type_inferred",
                        }
                    edges.append(_call_stub(
                        caller_symbol, callee, call_node.lineno, run_id,
                        module=_chain_module, dst_ref=_orm_ref,
                        call_construct="method", receiver_type_hint=chain_hint,
                        meta=chain_meta,
                    ))
        elif isinstance(func, ast.Name):
            # WI-zigah: bare call like `urlopen(x)` after
            # `from urllib.request import urlopen`, where Case 1 looked the
            # name up in `imports` but _lookup_symbol_by_module returned None
            # (stdlib/external target). Emit an unresolved edge keyed by the
            # recorded (module, original_name) pair.
            callee_name = func.id
            if callee_name in imports:
                module_name, original_name = imports[callee_name]
                # WI-jubag (instantiates half): a bare call to an imported EXTERNAL
                # name whose original name is PascalCase (Python's strong class-
                # naming convention: Path, MagicMock, Popen, ...) is a CONSTRUCTION,
                # not a plain call. Type it ``instantiates`` (evidence ``ast_new``)
                # so external constructions are recorded rather than misfiled as
                # ``calls``; snake_case/lower callables (helpers, factories) stay
                # ``calls``. The target is external/unresolved either way.
                _is_ctor = original_name[:1].isupper()
                edges.append(_call_stub(
                    caller_symbol, original_name, call_node.lineno, run_id,
                    module=module_name, instantiates=_is_ctor,
                ))
            elif (
                callee_name in PY_BUILTIN_CALLABLES
                and callee_name not in _caller_shadow
            ):
                # A bare call to any real builtin (``PY_BUILTIN_CALLABLES``) that
                # no enclosing scope rebinds emits a ``calls`` edge to
                # ``builtins`` (INV-foluz, WI-mitul). Case 1 found no import, so
                # without this arm nothing would be emitted: the io_primitives/
                # python.yaml ``builtins`` rows (fs_read/fs_write
                # functions=[open]) would be dead, and the ADR-0017 section 4
                # TERMINATING summary held for ``print`` (under both ``print``
                # and ``builtins.print``) could never be applied, because the
                # callee would never reach ``callees_at`` and the section 3a
                # walk would record an ESCAPE where it has an accounted-for step
                # (INV-busis). The receiver's .read()/.write() edges (WI-fuvuj,
                # module=file) are orthogonal to this open()-call edge.
                #
                # THE GATE IS "IS THIS A BUILTIN", NOT "IS THIS A CATALOGUED I/O
                # PRIMITIVE". ``BUILTIN_CONSTRUCTOR_NAMES`` answers the second
                # question and would keep ``print``/``len``/``input``/``eval``/
                # ``getattr`` out; see :data:`PY_BUILTIN_CALLABLES` for why the
                # two sets are separate.
                #
                # ``not in _caller_shadow`` IS THE HALF THAT MUST NOT BE DROPPED.
                # The arm ASSERTS the name is a builtin, so the only thing
                # standing between it and a fabrication is the refusal to trust a
                # name the enclosing scope rebound:
                # ``StreamWriter = codecs.getwriter('utf-8'); StreamWriter(data)``
                # must not mint ``python:builtins:0-0:StreamWriter:unresolved``.
                # The guard is spelled out here rather than left implicit in a
                # name set, because a name set grows (a catalogue-derived table
                # gains bare type names) and an implicit guard silently stops
                # holding when it does. ``_external_constructor_type`` refuses
                # the same names through its INV-kipor binding check; both
                # consumers must agree on what membership licenses.
                edges.append(_call_stub(
                    caller_symbol, callee_name, call_node.lineno, run_id,
                    module="builtins",
                ))
            elif callee_name not in _caller_shadow:
                # The residual arm (INV-foluz). A bare name that is not
                # imported, not a builtin and not bound in the enclosing scope —
                # a star-import, a name from a module the analyzer never read,
                # or a genuine typo. Other analyzers emit an unresolved edge in
                # this position (``make_unresolved_edge``), and the sibling
                # ATTRIBUTE arm above emits
                # ``python:external:0-0:<attr>:unresolved`` for the same reason
                # (see its "would cost twice" note).
                #
                # ``external`` RATHER THAN ``builtins``: the callee is genuinely
                # unknown here. Writing ``builtins`` would assert a language fact
                # that is false, which is the failure the arm above guards; the
                # ``external`` placeholder is the one the matcher already
                # degrades on and the one INV-linub's module-key axis names as a
                # SENTINEL notion (ADR-0051).
                #
                # STILL REFUSED: a name bound anywhere in the LEGB chain. It
                # is a call, but its callee is a value some enclosing scope
                # produced, so neither ``builtins`` nor ``external`` describes it
                # and inventing an edge would put a name in the module slot that
                # names nothing. This refusal is what keeps
                # `function(request, ...)` (an enclosing decorator's parameter)
                # out of the graph. Left unemitted rather than guessed.
                #
                # The ``dst_ref`` stays stated (module ``external``): the
                # recovery linker refuses a stub whose ``dst_ref`` states a
                # module, and a bare call of an unknown name is not its to bind
                # by name.
                edges.append(_call_stub(
                    caller_symbol, callee_name, call_node.lineno, run_id,
                    dst_ref=ExternalRef(
                        lang="python", module_path="external", name=callee_name
                    ),
                ))

    _stamp_call_arg_shape(
        edges, _edges_before_this_call, call_node, module_imports
    )


def extract_nodes(py_file: Path, global_symbols: dict[str, Symbol] | None = None) -> AnalysisResult:
    """
    Extract function/class definitions and call edges from a Python file.

    Returns an AnalysisResult with symbols and edges.
    Gracefully handles syntax errors and encoding issues.

    Note: For cross-file call detection, use analyze_python() instead.
    This function only detects intra-file calls for backwards compatibility.
    """
    file_analysis, _ = _extract_file_analysis(py_file)
    if file_analysis is None:
        return AnalysisResult(symbols=[], edges=[], usage_contexts=[])

    # For single-file analysis, only detect local calls.
    # WI-higap: create a run so Edge constructions have a valid origin_run_id.
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    edges = _extract_edges(
        file_analysis.tree, file_analysis.symbol_by_name, {}, {},
        file_analysis.module_imports,
        run_id=run.execution_id,
        nested_by_parent_id=file_analysis.nested_by_parent_id,
        func_symbol_by_node_id=file_analysis.func_symbol_by_node_id,
        class_symbol_by_node_id=file_analysis.class_symbol_by_node_id,
        enclosing_func_id=file_analysis.enclosing_func_id,
        local_names_by_func_id=file_analysis.local_names_by_func_id,
        method_to_enclosing_class_id=file_analysis.method_to_enclosing_class_id,
        methods_by_class_id=file_analysis.methods_by_class_id,
        local_classes_by_func_id=file_analysis.local_classes_by_func_id,
        property_getter_by_path_name=_build_property_getter_index(
            file_analysis.symbols
        ),
    )
    return AnalysisResult(
        symbols=file_analysis.symbols,
        edges=edges,
        usage_contexts=file_analysis.usage_contexts,
    )


#: ADR-0068 step 8. When set, called once per file before its second pass
#: with the tables other files built (``_pass2_tables``); a
#: :class:`~hypergumbo_core.recorded_reads.Recorder` it returns records every
#: read the file's second pass makes of them, and the file's own symbols as
#: that pass found them (other files' passes mutate them, e.g.
#: ``re_exported``). None (the default) reads the tables directly.
PASS2_TAP: Callable[[Path, dict[str, object]], "Recorder | None"] | None = None


def _pass2_tables(py_file: Path, analysis: FileAnalysis, **tables: Any) -> dict[str, Any]:
    """The tables a file's second pass reads that other files built, by name,
    each behind a recording facade when :data:`PASS2_TAP` returns a recorder
    for this file. The file's own pass-1 tables are not wrapped: its bytes
    decide them, except its symbols, which are recorded whole as
    ``own.symbols``. Values are typed Any because a recording facade stands
    in for the table it wraps."""
    tap = PASS2_TAP
    if tap is None:
        return tables
    recorder = tap(py_file, {**tables, "own.symbols": analysis.symbols})
    if recorder is None:
        return tables
    recorder.read_whole("own.symbols", analysis.symbols)
    return {name: recorder.wrap(name, target) for name, target in tables.items()}


#: ADR-0068 step 9: second-pass reuse counters for the current process
#: (``hit``: reused as stored; ``repointed``: reused with moved nodes'
#: ids re-pointed; ``stale``: a recorded read answered differently; ``miss``:
#: no usable entry). Tests and measurements read them.
PASS2_CACHE_STATS: Counter[str] = Counter()

#: The environment variable naming the second-pass cache's directory.
PASS2_CACHE_ENV = "HYPERGUMBO_PY_PASS2_CACHE"

_Pass2Edges = tuple[list[Edge], list[Edge]]


def _pass2_cached(
    py_file: Path,
    analysis: FileAnalysis,
    key_inputs: tuple[Path | None, list[Path] | None],
    run_id: str,
    tables: dict[str, Any],
    compute: Callable[[dict[str, Any]], _Pass2Edges],
    repointer: Callable[[], Repointer],
) -> _Pass2Edges:
    """A file's second-pass edges, through the second-pass cache when
    ``HYPERGUMBO_PY_PASS2_CACHE`` names a directory (ADR-0068 step 9).

    An entry, keyed like the first pass's (the file's bytes and path, the
    repo and source roots, the analyzer identity), holds the edges and the
    :class:`Recorder` of every read the pass made of ``tables`` (the tables
    other files built) and of the file's own symbols. It is reused as stored
    when every read answers the same now; reused with node ids re-pointed
    (:class:`Repointer`) when the reads answer the same once locations are
    dropped and the keys that named moved nodes are re-pointed; and redone
    otherwise. A pass that wrote to a shared table is never stored.
    ``PASS2_TAP``, a measurement hook, turns the cache off.
    """
    value = os.environ.get(PASS2_CACHE_ENV)
    if not value or PASS2_TAP is not None:
        return compute(_pass2_tables(py_file, analysis, **tables))
    key = _pass1_key(py_file, *key_inputs, analysis.source.encode("utf-8", "surrogatepass"))
    entry = Path(value) / key[:2] / f"{key}.pass2.pickle"
    probe = {**tables, "own.symbols": analysis.symbols}
    try:
        recorder, call_edges, import_edges = pickle.loads(entry.read_bytes())  # noqa: S301 - own entries
    except Exception:  # a missing, damaged or foreign entry is a miss
        PASS2_CACHE_STATS["miss"] += 1
    else:
        if recorder.matches(probe):
            PASS2_CACHE_STATS["hit"] += 1
            for edge in (*call_edges, *import_edges):
                edge.origin_run_id = run_id
            return call_edges, import_edges
        point = repointer()
        fresh = recorder.repointed(probe, point)
        if fresh is not None:
            moved = _repointed([*call_edges, *import_edges], point, run_id)
            if moved is not None:
                PASS2_CACHE_STATS["repointed"] += 1
                result = moved[:len(call_edges)], moved[len(call_edges):]
                _pass2_store(entry, fresh, result)
                return result
        PASS2_CACHE_STATS["stale"] += 1
    recorder = Recorder()
    recorder.read_whole("own.symbols", analysis.symbols)
    result = compute({name: recorder.wrap(name, target) for name, target in tables.items()})
    if recorder.reusable:
        _pass2_store(entry, recorder, result)
    return result


def _pass2_store(entry: Path, recorder: Recorder, result: _Pass2Edges) -> None:
    """Write a second-pass cache entry; a read whose arguments do not
    pickle leaves it unstored."""
    try:
        blob = pickle.dumps((recorder, *result), protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:
        return
    entry.parent.mkdir(parents=True, exist_ok=True)
    partial = entry.with_name(f"{entry.name}.{os.getpid()}.tmp")
    partial.write_bytes(blob)
    os.replace(partial, entry)


def _repointed(edges: list[Edge], point: Repointer, run_id: str) -> list[Edge] | None:
    """``edges`` with every node id ``point`` re-points replaced, their ids
    and keys minted again; None when an endpoint is ambiguous or an edge's id
    or key was not minted from its endpoints (it could not be minted again)."""
    for edge in edges:
        ends = (edge.src, edge.dst, *(edge.derived_from or ()))
        if any(point.ambiguous(end) for end in ends):
            return None
        src, dst = point(edge.src), point(edge.dst)
        if (src, dst) != (edge.src, edge.dst):
            if edge.id != mint_edge_id(edge.src, edge.dst, edge.edge_type, edge.line):
                return None
            if edge.edge_key not in (None, _compute_edge_key(edge.src, edge.dst, edge.edge_type)):
                return None
            edge.id = mint_edge_id(src, dst, edge.edge_type, edge.line)
            if edge.edge_key is not None:
                edge.edge_key = _compute_edge_key(src, dst, edge.edge_type)
            edge.src, edge.dst = NodeId(src), dst
        if edge.derived_from is not None:
            edge.derived_from = [point(i) for i in edge.derived_from]
        if edge.meta is not None:
            edge.meta = translated(edge.meta, point)
        edge.origin_run_id = run_id
    return edges


def _second_pass_edges(
    py_file: Path, analysis: FileAnalysis, module_name: str, run_id: str,
    dataflow_config: Any, cross: dict[str, Any],
) -> _Pass2Edges:
    """One file's second pass: its call edges, annotated with access modes,
    and its import edges, read from ``cross`` (the tables other files
    built, possibly behind recording facades)."""
    call_edges = _extract_edges(
        analysis.tree, analysis.symbol_by_name, analysis.imports,
        cross["global_symbols"],
        analysis.module_imports, cross["resolver"], cross["sym_by_path_name"],
        imports_by_path=cross["imports_by_path"],
        run_id=run_id,
        property_getter_by_path_name=cross["property_getter_by_path_name"],
        nested_by_parent_id=analysis.nested_by_parent_id,
        func_symbol_by_node_id=analysis.func_symbol_by_node_id,
        class_symbol_by_node_id=analysis.class_symbol_by_node_id,
        enclosing_func_id=analysis.enclosing_func_id,
        local_names_by_func_id=analysis.local_names_by_func_id,
        own_imports_by_func_id=analysis.own_imports_by_func_id,
        method_to_enclosing_class_id=analysis.method_to_enclosing_class_id,
        methods_by_class_id=analysis.methods_by_class_id,
        local_classes_by_func_id=analysis.local_classes_by_func_id,
        module_to_file_id=cross["module_to_file_id"],
        interprocedural_param_types=cross["interprocedural_param_types"],
        class_maps=cross["class_maps"],
        field_maps_by_class_id=cross["field_maps"],
        django_index=cross["django_index"],
        call_resolver=cross["call_resolver"],
    )
    # ADR-0015: annotate edges with access_mode from Python AST context.
    # Pass source + python.yaml config so library_patterns (e.g. .append,
    # .write, .send → write) can fall back when the AST positional walk
    # leaves a call edge unclassified.  Without the source and config,
    # library_patterns would be dead code for Python.
    call_edges = annotate_dataflow_ast(
        call_edges, analysis.tree,
        source=analysis.source,
        config=dataflow_config,
    )
    import_edges = _extract_import_edges(
        analysis.tree, str(py_file), module_name, cross["global_symbols"],
        cross["resolver"], module_to_file_id=cross["module_to_file_id"],
        run_id=run_id,
    )
    return call_edges, import_edges


# ADR-0057 §10 (WI-kokiz): this analyzer declares its merge anchor so a second
# Python producer (pyright / scip-python, WI-nanom) can pair with its records:
# a method is named ``Class.method`` here, so the declaration key is the last
# segment under the taxonomy's declared ``.`` separator, over the ITEM span.
# While it is the sole Python producer the declaration costs nothing, and it
# lets a plugin backend pair with this analyzer's records without a change
# here.
@register_analyzer(
    "python",
    supports_max_files=True,
    merge=MergeAnchor(
        name_key=last_segment(QUALIFIED_NAME_SEPARATORS["python"]),
        span_role=SPAN_ROLE_ITEM,
        # Nothing to declare: every tracked attribute's default is absent
        # (INV-kubup), so each record says for itself whether this
        # producer observed it (ADR-0057 §10).
        observes=(),
    ),
)
def analyze_python(
    repo_root: Path, max_files: int | None = None
) -> AnalysisResult:
    """
    Analyze all Python files in a repository.

    Returns an AnalysisResult with all detected symbols, edges, and provenance.
    Supports cross-file call detection via import resolution.

    Args:
        repo_root: Root directory of the repository
        max_files: Optional limit on number of files to analyze
    """
    import time

    start_time = time.time()

    # Create analysis run for provenance tracking
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Detect src/ layout source roots (PEP 517/518 + monorepo
    # packages/<pkg>/src/<mod>/ layouts — WI-davan E1).
    source_roots = _detect_source_roots(repo_root)

    # First pass: collect all symbols and imports from all files
    file_analyses: dict[Path, FileAnalysis] = {}
    files_skipped = 0
    for py_file in find_python_files(repo_root, max_files=max_files):
        analysis, fail_reason = _extract_file_analysis_cached(py_file, repo_root, source_roots)
        if analysis is not None:
            file_analyses[py_file] = analysis
        else:
            files_skipped += 1
            # INV-buhur: record the dropped file so consumers can detect
            # partially-analyzed repos. Path is repo-relative when possible.
            try:
                rel = str(py_file.relative_to(repo_root))
            except ValueError:  # pragma: no cover  # defensive: should always be under repo_root
                rel = str(py_file)
            run.record_failed_file(rel, fail_reason or "parse failure")

    # Build global symbol table: (module_name, symbol_name) -> Symbol
    global_symbols: dict[tuple[str, str], Symbol] = {}
    for py_file, analysis in file_analyses.items():
        module_name = _module_name_from_path(py_file, repo_root, source_roots)
        # INV-nuzas: a package's __init__.py *is* the package module. A symbol
        # DEFINED in ``pkg/__init__.py`` is importable/callable as ``pkg.<name>``,
        # but _module_name_from_path keys it under ``pkg.__init__`` — so a
        # cross-module call/import to such a symbol would miss the (module,
        # name) lookup and leak to an external_symbol twin. So __init__-defined
        # symbols are also registered under the importable package name. (The
        # re-export aliasing below covers names IMPORTED into __init__; this
        # covers names DEFINED there. The ``pkg.__init__`` key is kept as well.)
        keys = [module_name]
        if py_file.name == "__init__.py":
            package_name = module_name.rsplit(".__init__", 1)[0]
            if package_name != module_name:
                keys.append(package_name)
        # The file's own registry, module-qualified: every declaration under
        # its full scope chain (``A.B``, ``A.B.go``), so ``(module, "B")`` is
        # a module-level ``B`` and never a class nested somewhere in the
        # module. The file symbol keeps its path name. Route markers are not
        # declarations and are not registered.
        for name, symbol in analysis.symbol_by_name.items():
            if name == "<module>":
                name = symbol.name
            for key in keys:
                global_symbols[(key, name)] = symbol

    # Process re-exports from __init__.py files
    # When __init__.py does "from .submodule import helper", add an alias
    # so that "from package import helper" resolves to the real symbol
    for py_file, analysis in file_analyses.items():
        if py_file.name != "__init__.py":
            continue

        module_name = _module_name_from_path(py_file, repo_root, source_roots)
        # Package name is module name without .__init__ suffix
        package_name = module_name.rsplit(".__init__", 1)[0]

        for local_name, (resolved_module, original_name) in analysis.imports.items():
            # Check if this import points to a known symbol (with suffix matching)
            source_symbol = _lookup_symbol_by_module(
                global_symbols, resolved_module, original_name
            )
            if source_symbol:
                # Add alias: (package, local_name) -> source_symbol
                global_symbols[(package_name, local_name)] = source_symbol
                # Mark the source symbol as re-exported from __init__.py
                # so library-export patterns can detect it
                if "re_exported" not in source_symbol.modifiers:
                    source_symbol.modifiers.append("re_exported")

    # Re-export resolution for NON-package facade modules (WI-hotug, INV-nuzas).
    # A plain module (e.g. ``compact.py`` doing
    # ``from .tier import parse_tier_spec``) re-exports exactly like a package
    # ``__init__`` does, so a cross-module ``from compact import parse_tier_spec;
    # parse_tier_spec()`` must resolve to the real function instead of dead-ending
    # at a phantom workspace ``external_symbol``. Deliberately kept distinct from
    # the __init__ pass above:
    #   * EXACT module match only (``global_symbols.get((resolved_module, name))``),
    #     NOT the suffix-matching ``_lookup_symbol_by_module``. Suffix matching is
    #     the src-layout affordance the __init__ pass needs, but on the non-package
    #     surface it would let a facade's ``from json import dumps`` re-export bind
    #     to a coincidentally-suffixed in-tree ``pkg/json.py`` (a confidently-wrong
    #     INV-fahub violation). Exact match resolves intra-repo re-exports and fails
    #     SAFE (to a phantom) otherwise.
    #   * the ``re_exported`` modifier stays __init__-only (above) — visibility.py /
    #     library-exports.yaml consume it as a package-surface signal.
    # The ``(module_name, local_name) in global_symbols`` skip is a single guard
    # doing double duty: a locally-DEFINED same-name symbol (already registered by
    # the build loop) wins over the re-export, and an alias added in a prior
    # iteration is not re-processed. The bounded fixed point (cap 5) chases N-hop
    # re-export chains; because ``.get`` reads the live table, a chain often
    # collapses in one pass, and a chain deeper than the cap fails safe to a phantom.
    for _ in range(5):
        changed = False
        for py_file, analysis in file_analyses.items():
            if py_file.name == "__init__.py":
                continue
            module_name = _module_name_from_path(py_file, repo_root, source_roots)
            for local_name, (resolved_module, original_name) in analysis.imports.items():
                if (module_name, local_name) in global_symbols:
                    continue  # locally defined, or already aliased — leave it
                source_symbol = global_symbols.get((resolved_module, original_name))
                if source_symbol is not None:
                    global_symbols[(module_name, local_name)] = source_symbol
                    changed = True
        if not changed:
            break

    # INV-nuzas: map every in-tree dotted module name to its
    # first-party file-anchor id, so imports of workspace-sibling modules resolve
    # to real in-repo nodes instead of dangling to phantom external_symbol
    # boundary nodes. Built from the absolute py_file paths (the same form
    # _make_file_id uses for the import-edge SOURCE); the orchestrator
    # relativizes every id uniformly afterward, so dst and src stay consistent.
    module_to_file_id: dict[str, str] = {}
    for py_file in file_analyses:
        module_name = _module_name_from_path(py_file, repo_root, source_roots)
        file_id = _make_file_id(str(py_file))
        module_to_file_id[module_name] = file_id
        if py_file.name == "__init__.py":
            # A package is importable by its package name (module sans .__init__).
            package_name = module_name.rsplit(".__init__", 1)[0]
            module_to_file_id[package_name] = file_id

    # Create resolver for efficient lookups in Pass 2 (with cached indexes).
    # It keeps the dotted-suffix match for what is not a call: ``imports``
    # edges, decorators, route handlers, the Django relation index. A file's
    # CALLS look a module up through ``_ModuleFiles`` (the exact file the
    # import names; ADR-0064), one resolver per importing file.
    resolver = SymbolResolver(global_symbols)
    # The project's declared dependencies: read once, for the lookup (a
    # declared module is never a neighbouring file) and for the boundary
    # nodes' ``directness`` stamp below (WI-nunuj).
    from hypergumbo_lang_mainstream.py_deps import parse_python_dependencies
    py_manifest = parse_python_dependencies(repo_root)
    module_files = _ModuleFiles(
        file_analyses, repo_root, source_roots, module_to_file_id,
        frozenset(py_manifest.entries),
    )
    call_resolvers: dict[Path, SymbolResolver] = {
        py_file: _ImportedFileResolver(module_files, py_file, resolver)
        for py_file in file_analyses
    }
    # What each file's imports bind, handed to the shared call resolution
    # (ADR-0064, piece b): every file has a table, an empty one included.
    import_scopes: dict[str, ImportScope] = {
        str(py_file): _import_scope(py_file, analysis, module_files)
        for py_file, analysis in file_analyses.items()
    }

    # Build (path, name) -> symbol index for O(1) lookups in typed method
    # resolution, instead of an O(n) scan of global_symbols.items() per lookup.
    # WI-fihun: each file's import table, keyed by the ``Symbol.path`` its
    # symbols carry, so a declared return type resolves in the DEFINING
    # module's namespace (``_resolve_return_type_class``).
    _imports_by_path: dict[str, dict[str, tuple[str, str]]] = {
        analysis.symbols[0].path: analysis.imports
        for analysis in file_analyses.values() if analysis.symbols
    }
    _sym_by_path_name: dict[tuple[str, str], Symbol] = {}
    for (_mod, sym_name), sym in global_symbols.items():
        key = (sym.path, sym_name)
        # First entry wins
        if key not in _sym_by_path_name:
            _sym_by_path_name[key] = sym

    # Property-getter index built from the per-file symbols, before any
    # collapse (global_symbols above is collapsed last-write-wins, so a
    # read-write property's getter is masked there by its @x.setter/@x.deleter;
    # WI-sizut).
    _property_getter_by_path_name = _build_property_getter_index(
        [s for a in file_analyses.values() for s in a.symbols]
    )

    # Route registrations naming a handler of another file, through the
    # registering file's imports.
    for _rr_analysis in file_analyses.values():
        _resolve_imported_route_handlers(
            _rr_analysis, global_symbols, resolver, _sym_by_path_name,
        )
        _settle_registrations(
            _rr_analysis, global_symbols, resolver, _sym_by_path_name,
        )

    # Type UNANNOTATED receiver parameters from the call
    # sites that pass them. Runs BETWEEN the symbol pass and the edge pass
    # because it needs `global_symbols` (a callee is frequently imported) and
    # its result is an INPUT to edge extraction (INV-fibis).
    #
    # THE AGREEMENT RULE IS APPLIED HERE, ACROSS FILES, and that placement is
    # the point: a per-file collapse would let two files disagree silently,
    # each confidently typing the same parameter differently. A minted hint is
    # TRUSTED downstream — it bypasses both `gate_named_entry` and the
    # `ambiguous_names` net by design — so a position with two observed types
    # is dropped rather than resolved by any tie-break.
    _call_site_types: dict[tuple[str, int], set[str]] = {}
    for _cs_file, _cs_analysis in file_analyses.items():
        # ``FileAnalysis.tree`` is typed ``ast.AST | None``; every entry in
        # ``file_analyses`` came from a successful parse, so the narrowing is
        # a type-level statement of an invariant the loop above establishes.
        if not isinstance(_cs_analysis.tree, ast.Module):  # pragma: no cover
            continue
        for _cs_key, _cs_seen in _collect_call_site_param_types(
            _cs_analysis.tree, _cs_analysis.symbol_by_name,
            _cs_analysis.imports, _cs_analysis.module_imports, global_symbols,
            call_resolvers[_cs_file],
        ).items():
            _call_site_types.setdefault(_cs_key, set()).update(_cs_seen)
    interprocedural_param_types: dict[tuple[str, int], str] = {
        _k: next(iter(_v))
        for _k, _v in _call_site_types.items()
        if len(_v) == 1
    }

    # Second pass: extract edges with cross-file resolution
    # INV-mumov: every class's ``__init__`` field types, once, BEFORE any file's
    # edges, re-keyed by class-symbol id so ``svc.conn.execute()`` in a file
    # that only imports ``Service`` binds through the class's own map. A
    # same-short-name class twice in one file is dropped from the by-id maps
    # (its per-file inference is last-write-wins, WI-supat).
    _class_maps_by_file: dict[Path, tuple[
        dict[str, dict[str, Symbol]],
        dict[str, frozenset[str]],
        dict[str, dict[str, str]],
    ]] = {}
    _field_types_by_class_id: dict[str, dict[str, Symbol]] = {}
    _external_field_types_by_class_id: dict[str, dict[str, str]] = {}
    for _cm_file, _cm_analysis in file_analyses.items():
        if not isinstance(_cm_analysis.tree, ast.Module):  # pragma: no cover
            continue
        _cm_counts = _class_name_counts(_cm_analysis.tree)
        _cm_maps = _collect_class_field_maps(
            _cm_analysis.tree, _cm_analysis.symbol_by_name, _cm_analysis.imports,
            global_symbols, _cm_analysis.module_imports, call_resolvers[_cm_file],
            _cm_counts,
            interprocedural_param_types,
            class_symbol_by_node_id=_cm_analysis.class_symbol_by_node_id,
        )
        _class_maps_by_file[_cm_file] = _cm_maps
        # The maps are keyed by SHORT class name; a name the file declares
        # once names one class, nested or not, found among the file's class
        # symbols (the registry keys a nested class by its chain).
        _cm_by_short = {
            _c.name: _c for _c in _cm_analysis.class_symbol_by_node_id.values()
        }
        for _cm_name in set(_cm_maps[0]) | set(_cm_maps[2]):
            _cm_sym = _cm_by_short.get(_cm_name)
            if _cm_sym is None or _cm_counts.get(_cm_name, 0) > 1:
                continue
            if _cm_name in _cm_maps[0]:
                _field_types_by_class_id[_cm_sym.id] = _cm_maps[0][_cm_name]
            if _cm_name in _cm_maps[2]:
                _external_field_types_by_class_id[_cm_sym.id] = _cm_maps[2][_cm_name]
    # WI-gulaz: the Django relation index, once per repository, for the same
    # reason the field maps are built here -- the declaring file is not the
    # calling file. ``None`` when the repository declares no relation, so a
    # non-Django tree skips every Django-specific path.
    _django_index: DjangoRelationIndex | None = _collect_django_relation_index(
        file_analyses, global_symbols, resolver,
    ) or None
    # WI-zamud: the test-fixture half, AFTER the relation index because typing
    # ``self.orga = Organizer.objects.create(...)`` needs the manager rule the
    # index carries. A repository with no Django models never reaches it.
    # WI-valav's property pass runs first, so a fixture built through a model
    # property (``self.fee = self.order.fees.create(...)``) binds too.
    if _django_index is not None:
        _collect_django_property_managers(
            file_analyses, _django_index, global_symbols, resolver,
        )
        _collect_django_setup_fields(
            file_analyses, _django_index, global_symbols, resolver,
        )
    all_symbols: list[Symbol] = []
    all_edges: list[Edge] = []
    all_usage_contexts: list[UsageContext] = []
    # Load python.yaml dataflow config once for library_patterns fallback
    # in annotate_dataflow_ast (per-file is wasteful — it's a static config).
    py_dataflow_config = get_dataflow_config("python")
    # ADR-0068 step 9: this run's node ids, for re-pointing a reused second
    # pass's edges at nodes that moved; built once, only when one is needed.
    later_ids = functools.cache(lambda: Repointer(
        symbol.id for each in file_analyses.values() for symbol in each.symbols))
    for py_file, analysis in file_analyses.items():
        module_name = _module_name_from_path(py_file, repo_root, source_roots)

        # Set origin on symbols
        for symbol in analysis.symbols:
            symbol.origin = [PASS_ID]
            symbol.origin_run_id = run.execution_id
        all_symbols.extend(analysis.symbols)

        # The second pass (WI-higap: run_id plumbed at construction so
        # Edge.__post_init__ enforcement passes without orchestrator backfill).
        # ADR-0068 steps 8 and 9: the tables other files built are read
        # through a recording facade when PASS2_TAP or the second-pass cache
        # asks for one, and the cache can answer for the whole pass.
        call_edges, import_edges = _pass2_cached(
            py_file, analysis, (repo_root, source_roots), run.execution_id,
            {
                "global_symbols": global_symbols, "resolver": resolver,
                "sym_by_path_name": _sym_by_path_name, "imports_by_path": _imports_by_path,
                "property_getter_by_path_name": _property_getter_by_path_name,
                "module_to_file_id": module_to_file_id,
                "interprocedural_param_types": interprocedural_param_types,
                "class_maps": _class_maps_by_file.get(py_file),
                "field_maps": (_field_types_by_class_id, _external_field_types_by_class_id),
                "django_index": _django_index, "call_resolver": call_resolvers[py_file],
            },
            functools.partial(_second_pass_edges, py_file, analysis, module_name,
                              run.execution_id, py_dataflow_config),
            later_ids,
        )
        all_edges.extend(call_edges)
        all_edges.extend(import_edges)

        # Collect usage contexts
        all_usage_contexts.extend(analysis.usage_contexts)

    # Extract inheritance edges (META-001: base_classes metadata -> extends edges)
    # Build multi-value class lookup: name -> list of candidates
    # (a single-value dict would be last-writer-wins: in Django, the many
    # classes named 'Model' would all resolve to one test stub instead of
    # django.db.models.base.Model)
    class_by_name: dict[str, list[Symbol]] = {}
    for sym in all_symbols:
        if sym.kind == "class":
            class_by_name.setdefault(sym.name, []).append(sym)

    # Build symbol ID -> file-level imports mapping for disambiguation
    sym_file_imports: dict[str, dict[str, tuple[str, str]]] = {}
    sym_file_module_imports: dict[str, dict[str, str]] = {}
    for _py_file, analysis in file_analyses.items():
        for sym in analysis.symbols:
            sym_file_imports[sym.id] = analysis.imports
            sym_file_module_imports[sym.id] = analysis.module_imports

    # Create extends edges with import-aware disambiguation
    inheritance_edges = _extract_inheritance_edges(
        all_symbols, class_by_name, sym_file_imports, run, module_to_file_id,
        sym_file_module_imports, module_files, import_scopes,
    )
    all_edges.extend(inheritance_edges)

    # Update run metadata
    run.files_analyzed = len(file_analyses)
    run.files_skipped = files_skipped
    run.duration_ms = int((time.time() - start_time) * 1000)

    # The pyproject.toml deps (``py_manifest``, read above) give boundary
    # nodes a ``directness`` stamp (WI-nunuj). Every boundary node stays
    # tier 3 (ADR-0041); an empty manifest → no entries → no stamp.
    return AnalysisResult(
        symbols=all_symbols,
        edges=all_edges,
        usage_contexts=all_usage_contexts,
        run=run,
        dependency_manifest=py_manifest if py_manifest.entries else None,
        import_scopes=import_scopes,
    )
