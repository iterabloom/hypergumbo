# SPDX-License-Identifier: AGPL-3.0-or-later
"""QML (Qt Modeling Language) analyzer: symbols by regex patterns, calls by the qmljs grammar.

QML is a declarative UI language used with Qt. Files (.qml) define
UI components with properties, signals, functions, and nested elements.

How It Works
------------
Symbols come from line patterns; calls come from the ``qmljs`` grammar of
tree-sitter-language-pack:
1. Find all .qml files
2. Scan each file once, line by line. The first pattern that matches a line
   wins, in this order: component definition (root element type), property
   declaration, signal declaration, JavaScript function, id declaration
3. Parse the file with ``qmljs`` and read every call of its JavaScript
   (``_read_calls``): function bodies, property bindings and ``onX:``
   handlers. Each declaration the grammar finds is matched to the symbol of
   step 2 by (line, kind, name); the symbols themselves are not re-derived
   from the tree, so no symbol id moves with the grammar.

Shapes (WI-gifak decision D2)
-----------------------------
A ``function`` symbol takes the ``shape_id`` of the ``function_declaration``
the grammar gives on its line with its name (``_stamp_function_shapes``,
step 3's tree): name, parameters and body, so two functions of one
skeleton share a shape and a different body does not. The other kinds
(component, property, signal, id) carry none; ``repeat-finder`` does not
compare them. QML functions carry no complexity figure.

Symbols Extracted
-----------------
- **component**: Root QML type (Rectangle, Item, ApplicationWindow)
- **property**: Property declarations (property int width: 100)
- **signal**: Signal declarations (signal clicked(int x, int y))
- **function**: JavaScript functions (function doSomething() {})
- **id**: Element identifiers (id: myButton)

Identity (WI-tusad)
-------------------
Every symbol mints the ADR-0035 producer stable_id with
``overload_arity.declared_arity_stable_id`` (no arity: a QML object holds one
function, signal or property of a name), qualified by the chain of object
declarations enclosing it. The scan tracks that chain by brace depth: a line
opening ``Type {`` (or ``prop: Type {``) pushes an element, labelled ``Type``
(``prop:Type`` for a property-valued object), with ``#id`` appended once its
``id:`` line is seen; the closing brace pops it. So
``run`` in the root ``Item`` and ``run`` in a nested ``Rectangle`` hash as
``Item.run`` and ``Item.Rectangle.run``. Before, nothing computed a stable_id
and every symbol rode the backstop floor key (kind, file, bare name), which
those two share, so both were null. Known gaps: braces inside a multi-line
``/* */`` comment or template literal unbalance the count, and two sibling
elements of one type without ids tie (the per-file split pass numbers them).

Calls (WI-pinaj)
----------------
What a name in QML's JavaScript means is the "Scope and Naming Resolution"
page of the Qt documentation (qtqml-documents-scope). The page gives no
single numbered order; what it does rank: the JavaScript scope (locals,
parameters, inner functions) before everything ("JavaScript Scope"); ids
before "other property names (except for those in the JavaScript Scope)",
the scope object's included ("Component Scope"). It names the scope object's
properties ("Binding Scope Object") and the root object's ("Component
Scope") as both visible and does not order the two, so a name both declare
is unresolved here rather than a pick. The reader binds only inside the
caller's own file:

- A bare call ``f()``: the functions declared in the enclosing JavaScript
  blocks, a parameter or local of that name (a value: unresolved), then an
  id of the component of that name (an object: unresolved), then a function
  or signal declared directly in the scope object or the component's root
  object, exactly one of them. Bound: ``resolved_by="lexical_scope"``.
- A ``Component {}`` (a delegate) declares a component whose scope is a
  child of the outer one ("Component Instance Hierarchy": "inline
  sub-components whose component scopes are implicitly scoped as children
  of the outer component"; its own name wins): its object is the root of
  that component, its ids are its own and invisible outside, and a name it
  does not hold is looked up in the outer component's ids and root. An
  inline ``component Name: Type {}`` is not what that example shows and the
  page does not speak to it: it is read as a component of its own (own
  root, own ids, no outer scope), so such a call stays unresolved rather
  than reaching the outer component.
- ``id.f()`` where ``id`` is an id of the component (or of an outer one,
  for a ``Component {}``): a function or signal
  declared in that object. Bound: ``resolved_by="receiver_type"`` (the id
  names the object; the member is looked up on it). When the object does not
  declare ``f`` and its type is a component of the tree (a ``Type.qml`` in
  the caller's directory, which QML imports implicitly, or in a directory
  the file imports with ``import "dir" [as Q]``), the call goes out
  unresolved with ``receiver_type_hint=Type``; the members of another
  file's component are not bound here.
- A signal emit (``done()``, ``root.done()``) is a call of the ``signal``
  symbol.
- A handler ``onDone:`` written in an object that declares ``signal done``
  is the code the signal runs, so its calls come FROM the signal symbol:
  ``run -> done`` (the emit) and ``done -> helper`` (the handler) make the
  path ``run -> helper`` through ordinary ``calls`` edges, and no new edge
  type is needed. A handler with no call in it links nothing.
- Code outside a function and outside such a handler (a property binding,
  a handler of a library's signal, ``Component.onCompleted``) is called from
  the file's ``component`` symbol; a file whose root has no component symbol
  holds no such call.
- Names of the global object (ECMA-262, "The Global Object": ``parseInt``,
  ``Math``, ``JSON``, ``globalThis``, the typed arrays, ...; and the QML
  engine's additions, Qt documentation "QML Global Object": ``Qt``,
  ``qsTr``, ``print``, ``console``, ``XMLHttpRequest``, ``DOMException``,
  ...) are not calls of the repository: no edge, unless a scope declares
  the name first. ``_LIBRARY_NAMES`` lists both sections whole.
- Anything else (two declarations of one name in one scope, a name nothing
  visible declares, a call on a receiver that is not an id) is an
  unresolved edge from ``make_unresolved_edge``, with
  ``call_construct="method"`` for a call on a receiver. A callee that is
  not a name (``a[i]()``, ``f()()``) makes no edge, and ``new T()`` is not
  read.

Not read: QML inheritance (a root object whose type is another component of
the tree inherits its members), ``Connections`` targets, and module imports
resolved through a ``qmldir``.

Why This Design
---------------
- QML is the primary UI language for Qt/KDE applications
- Component hierarchy reveals UI structure
- Properties and signals define the component interface
- Functions contain business logic embedded in UI
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, NamedTuple, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import PASS_VERSION, AnalysisRun, Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    AnalysisResult,
    compute_shape_id,
    make_symbol_id,
    make_unresolved_edge,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import declared_arity_stable_id

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("qml")

# Root component: starts at col 0, capitalized word followed by {
_COMPONENT_RE = re.compile(r"^([A-Z]\w+(?:\.\w+)*)\s*\{", re.MULTILINE)
# property [type] name: value  or  property alias name: ref
_PROPERTY_RE = re.compile(
    r"^\s+(?:default\s+|required\s+|readonly\s+)*property\s+"
    r"(?:alias|var|bool|int|real|double|string|url|color|date|point|rect|size"
    r"|font|vector[234]d|quaternion|matrix4x4|list|[\w.]+)\s+"
    r"(\w+)",
    re.MULTILINE,
)
# signal name(params)
_SIGNAL_RE = re.compile(r"^\s+signal\s+(\w+)", re.MULTILINE)
# function name(params) { or function name(params) : type {
_FUNCTION_RE = re.compile(r"^\s+function\s+(\w+)\s*\(", re.MULTILINE)
# id: name
_ID_RE = re.compile(r"^\s+id\s*:\s*(\w+)", re.MULTILINE)


# An object declaration opening on this line: ``Type {`` or ``prop: Type {``.
_ELEMENT_RE = re.compile(r"^\s*(?:([\w.]+)\s*:\s*)?([A-Z]\w*(?:\.\w+)*)\s*\{")
# String literals and a trailing ``//`` comment, blanked before braces are counted.
_NOT_CODE_RE = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//.*$")


class _LinePattern(NamedTuple):
    """A member line pattern and the kind it declares."""

    kind: str
    regex: "re.Pattern[str]"


# Tried in order after the component pattern; the first match wins. Spelled
# ``kind="..."`` so a scan for the kinds a module emits finds them.
_MEMBER_PATTERNS = (
    _LinePattern(kind="property", regex=_PROPERTY_RE),
    _LinePattern(kind="signal", regex=_SIGNAL_RE),
    _LinePattern(kind="function", regex=_FUNCTION_RE),
    _LinePattern(kind="id", regex=_ID_RE),
)


@dataclass
class _Element:
    """One open object declaration of the scan (WI-tusad scope chain)."""

    type_name: str
    prop: Optional[str]
    open_depth: int
    element_id: Optional[str] = None

    @property
    def label(self) -> str:
        base = f"{self.prop}:{self.type_name}" if self.prop else self.type_name
        return f"{base}#{self.element_id}" if self.element_id else base


def _make_symbol_id(path: str, line: int, name: str, kind: str) -> NodeId:
    return make_symbol_id("qml", path, line, line, name, kind)


def find_qml_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all QML files."""
    yield from find_files(repo_root, ["*.qml"], max_files=max_files)


def _match_symbol(line: str) -> Optional[tuple[str, str]]:
    """``(kind, name)`` of the symbol a line declares, or ``None``.

    The first pattern that matches wins: component (root element type),
    property, signal, JavaScript function, id.
    """
    m = _COMPONENT_RE.match(line)
    if m:
        # Skip import statements that happen to match
        return ("component", m.group(1)) if m.group(1) != "import" else None
    for candidate in _MEMBER_PATTERNS:
        m = candidate.regex.match(line)
        if m:
            return candidate.kind, m.group(1)
    return None


#: Names of the global object a QML file's JavaScript runs in. ECMA-262, "The
#: Global Object": its value properties, function properties (URI handling
#: included), constructor properties and other properties, in that section's
#: order. Qt documentation, "QML Global Object"
#: (qtqml-javascript-qmlglobalobject): the host objects and functions the QML
#: engine adds. A call of one, bare or on it as the receiver, is not a call of
#: the repository unless a scope of the file declares the name first.
_LIBRARY_NAMES: frozenset[str] = frozenset({
    "globalThis", "Infinity", "NaN", "undefined",
    "eval", "isFinite", "isNaN", "parseFloat", "parseInt",
    "decodeURI", "decodeURIComponent", "encodeURI", "encodeURIComponent",
    "AggregateError", "Array", "ArrayBuffer", "AsyncDisposableStack", "BigInt",
    "BigInt64Array", "BigUint64Array", "Boolean", "DataView", "Date",
    "DisposableStack", "Error", "EvalError", "FinalizationRegistry",
    "Float16Array", "Float32Array", "Float64Array", "Function", "Int8Array",
    "Int16Array", "Int32Array", "Iterator", "Map", "Number", "Object", "Promise",
    "Proxy", "RangeError", "ReferenceError", "RegExp", "Set", "SharedArrayBuffer",
    "String", "SuppressedError", "Symbol", "SyntaxError", "TypeError",
    "Uint8Array", "Uint8ClampedArray", "Uint16Array", "Uint32Array", "URIError",
    "WeakMap", "WeakRef", "WeakSet",
    "Atomics", "JSON", "Math", "Reflect",
    "Qt", "qsTr", "qsTranslate", "qsTrId", "QT_TR_NOOP", "QT_TRANSLATE_NOOP",
    "QT_TRID_NOOP", "gc", "print", "console", "XMLHttpRequest", "DOMException",
})

#: Grammar nodes that declare a QML object (``Type {}``, ``Behavior on x {}``).
_OBJECT_NODES = frozenset({"ui_object_definition", "ui_object_definition_binding"})
#: A signal handler binding: ``onDone`` handles the signal ``done``.
_HANDLER_RE = re.compile(r"on([A-Z]\w*)")


@dataclass(eq=False)
class _Object:
    """One QML object declaration as the grammar reads it (WI-pinaj).

    ``members`` holds the function and signal declarations written directly in
    the object; ``component`` is the root object of the component it belongs
    to (``None`` for a root: the file's, an inline component's or a
    ``Component {}``'s), whose ``ids`` are the ids of that component and whose
    ``outer`` is the root of the component a ``Component {}`` is declared in.
    """

    type_name: str
    component: Optional["_Object"]
    outer: Optional["_Object"] = None
    members: dict[str, list["tree_sitter.Node"]] = field(default_factory=dict)
    ids: dict[str, "_Object"] = field(default_factory=dict)

    @property
    def root(self) -> "_Object":
        return self.component or self

    def components(self) -> Iterator["_Object"]:
        """The roots of the components whose scopes this object sees, innermost first."""
        root: Optional[_Object] = self.root
        while root is not None:
            yield root
            root = root.outer


class _Site(NamedTuple):
    """Where a call is written: its caller (``None``: the component), the
    signal its handler binding handles, its scope object and its JavaScript
    scopes, innermost first (name -> declarations; ``None`` for a value)."""

    caller: Optional[Symbol]
    handled: Optional[str]
    scope: _Object
    levels: list[dict[str, Optional[list["tree_sitter.Node"]]]]


def _text(node: Optional["tree_sitter.Node"], source: bytes) -> str:
    """A node's source text; ``""`` for a field the tree does not have."""
    if node is None:  # pragma: no cover - the grammar fills every field read here
        return ""
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _type(node: Optional["tree_sitter.Node"]) -> str:
    return node.type if node is not None else ""


def _key(node: "tree_sitter.Node") -> tuple[int, int]:
    return node.start_byte, node.end_byte


def _read_objects(program: "tree_sitter.Node", source: bytes) -> dict[tuple[int, int], _Object]:
    """Every object declaration of the file, with its members and its component's ids."""
    objects: dict[tuple[int, int], _Object] = {}
    stack: list[tuple["tree_sitter.Node", Optional[_Object]]] = [(program, None)]
    while stack:
        node, parent = stack.pop()
        if node.type in _OBJECT_NODES:
            type_name = _text(node.child_by_field_name("type_name"), source)
            if parent is None or _type(node.parent) == "ui_inline_component":
                obj = _Object(type_name, None)
            elif parent.type_name.rpartition(".")[2] == "Component":
                obj = _Object(type_name, None, outer=parent.root)
            else:
                obj = _Object(type_name, parent.root)
            objects[_key(node)] = obj
            for part in node.named_children:
                if part.type == "ui_object_initializer":
                    for member in part.named_children:
                        _read_member(obj, member, source)
            parent = obj
        stack.extend((child, parent) for child in node.named_children)
    return objects


def _read_member(obj: _Object, member: "tree_sitter.Node", source: bytes) -> None:
    if member.type in ("function_declaration", "ui_signal"):
        name = _text(member.child_by_field_name("name"), source)
        obj.members.setdefault(name, []).append(member)
    elif member.type == "ui_binding" and _text(member.child_by_field_name("name"), source) == "id":
        obj.root.ids[_text(member.child_by_field_name("value"), source).rstrip("; ")] = obj


def _bound_names(node: Optional["tree_sitter.Node"], source: bytes) -> Iterator[str]:
    """The identifiers a parameter list or a declarator binds (a pattern is read whole)."""
    if node is None:
        return
    if node.type in ("identifier", "shorthand_property_identifier_pattern"):
        yield _text(node, source)
    for child in node.named_children:
        yield from _bound_names(child, source)


def _javascript_level(
    node: "tree_sitter.Node", source: bytes,
) -> dict[str, Optional[list["tree_sitter.Node"]]]:
    """The names a JavaScript block, function or catch clause binds."""
    level: dict[str, Optional[list["tree_sitter.Node"]]] = {}
    for field_name in ("parameters", "parameter"):
        level.update(dict.fromkeys(_bound_names(node.child_by_field_name(field_name), source)))
    if node.type == "statement_block":
        for statement in node.named_children:
            if statement.type == "function_declaration":
                name = _text(statement.child_by_field_name("name"), source)
                level.setdefault(name, []).append(statement)  # type: ignore[union-attr]
            elif statement.type in ("lexical_declaration", "variable_declaration"):
                for declarator in statement.named_children:
                    level.update(dict.fromkeys(
                        _bound_names(declarator.child_by_field_name("name"), source)))
    return level


def _declaration_key(node: "tree_sitter.Node", source: bytes) -> tuple[int, str, str]:
    """The (line, kind, name) of the line-pattern symbol a declaration node matches."""
    kind = "signal" if node.type == "ui_signal" else "function"
    return node.start_point[0] + 1, kind, _text(node.child_by_field_name("name"), source)


def _site(
    call: "tree_sitter.Node", source: bytes,
    declared: dict[tuple[int, str, str], Symbol],
    objects: dict[tuple[int, int], _Object],
) -> Optional[_Site]:
    caller: Optional[Symbol] = None
    handled: Optional[str] = None
    levels = []
    ancestor = call.parent
    while ancestor is not None and ancestor.type not in _OBJECT_NODES:
        if caller is None and handled is None:
            if ancestor.type == "function_declaration":
                caller = declared.get(_declaration_key(ancestor, source))
            elif ancestor.type == "ui_binding":
                handler = _HANDLER_RE.fullmatch(_text(ancestor.child_by_field_name("name"), source))
                if handler is not None:
                    handled = handler.group(1)[0].lower() + handler.group(1)[1:]
        level = _javascript_level(ancestor, source)
        if level:
            levels.append(level)
        ancestor = ancestor.parent
    if ancestor is None:  # pragma: no cover - the grammar nests every call in an object
        return None
    return _Site(caller, handled, objects[_key(ancestor)], levels)


def _stamp_function_shapes(
    program: "tree_sitter.Node", source: bytes, symbols: list[Symbol],
) -> None:
    """Give each ``function`` symbol the ``shape_id`` of its
    ``function_declaration`` (WI-gifak decision D2).

    The symbols come from line patterns, so the declaration is found the way
    the call reader finds a caller: the node starting on the symbol's line
    with its name (:func:`_declaration_key`). That node holds the name, the
    parameters and the ``statement_block`` body, so the shape covers the
    body. A function the grammar does not see as a declaration there (a
    line the pattern matches inside a string or a broken file) keeps none.

    The shared walker is called by hand here because this analyzer keeps no
    ``FileAnalysis``: it is not a ``TreeSitterAnalyzer``, and its symbols do
    not come from the tree the shape is read from.
    """
    functions = {(s.span.start_line if s.span is not None else 0, s.kind, s.name): s
                 for s in symbols if s.kind == "function"}
    stack = [program]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type == "function_declaration":
            sym = functions.get(_declaration_key(node, source))
            if sym is not None:
                sym.shape_id = compute_shape_id(node)


def _read_calls(
    tree: "tree_sitter.Tree", source: bytes, symbols: list[Symbol],
    tree_types: dict[str, str], run_id: str,
) -> list[Edge]:
    """Every call of a file's JavaScript as an edge, or none (module docstring, "Calls")."""
    lines = [(s.span.start_line if s.span is not None else 0, s) for s in symbols]
    declared = {(line, s.kind, s.name): s for line, s in lines}
    components = {line: s for line, s in lines if s.kind == "component"}
    root = tree.root_node.child_by_field_name("root")
    component = components.get(root.start_point[0] + 1) if root is not None else None
    objects = _read_objects(tree.root_node, source)
    edges: list[Edge] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "call_expression":
            continue
        site = _site(node, source, declared, objects)
        if site is None:  # pragma: no cover - see _site
            continue
        caller = site.caller
        if caller is None and site.handled is not None:
            signals = [d for d in site.scope.members.get(site.handled, ()) if d.type == "ui_signal"]
            if len(signals) == 1:
                caller = declared.get(_declaration_key(signals[0], source))
        caller = caller or component
        if caller is None:
            continue
        edge = _call_edge(node, source, site, caller, declared, tree_types, run_id)
        if edge is not None:
            edges.append(edge)
    return edges


def _call_edge(
    call: "tree_sitter.Node", source: bytes, site: _Site, caller: Symbol,
    declared: dict[tuple[int, str, str], Symbol], tree_types: dict[str, str], run_id: str,
) -> Optional[Edge]:
    """The edge one call makes: bound in the file, unresolved with its facts, or none."""
    line = call.start_point[0] + 1
    callee = call.child_by_field_name("function")

    def stub(name: str, *, method: bool, hint: Optional[str] = None) -> Edge:
        return make_unresolved_edge(
            "qml", caller.id, name, line, PASS_ID, run_id,
            receiver_type_hint=hint, call_construct="method" if method else None,
        )

    def bind(decls: Optional[list["tree_sitter.Node"]], name: str, mark: str, *, method: bool) -> Edge:
        target = declared.get(_declaration_key(decls[0], source)) if decls and len(decls) == 1 else None
        if target is None:
            return stub(name, method=method)
        return Edge.create(
            src=caller.id, dst=target.id, edge_type="calls", line=line,
            evidence_type="ast_call_direct", origin=PASS_ID, origin_run_id=run_id,
            resolved_by=mark,
        )

    if _type(callee) == "identifier":
        name = _text(callee, source)
        for level in site.levels:
            if name in level:
                return bind(level[name], name, resolved_by.LEXICAL_SCOPE, method=False)
        for depth, root in enumerate(site.scope.components()):
            if name in root.ids:
                return stub(name, method=False)  # the name is an object (ids come first)
            holders = {site.scope, root} if depth == 0 else {root}
            found = [decl for holder in holders for decl in holder.members.get(name, ())]
            if found:
                return bind(found, name, resolved_by.LEXICAL_SCOPE, method=False)
        return None if name in _LIBRARY_NAMES else stub(name, method=False)
    if callee is None or callee.type != "member_expression":
        return None
    name = _text(callee.child_by_field_name("property"), source)
    receiver = callee.child_by_field_name("object")
    # The grammar gives ``undefined`` a node type of its own; it is a name of the global object.
    if _type(receiver) in ("identifier", "undefined"):
        head = _text(receiver, source)
        if not any(head in level for level in site.levels):
            target = next((root.ids[head] for root in site.scope.components() if head in root.ids), None)
            if target is not None:
                if name in target.members:
                    return bind(target.members[name], name, resolved_by.RECEIVER_TYPE, method=True)
                return stub(name, method=True, hint=tree_types.get(target.type_name))
            if head in _LIBRARY_NAMES:
                return None
    return stub(name, method=True)


def _tree_types(
    path: Path, program: "tree_sitter.Node", source: bytes, components: dict[str, set[str]],
) -> dict[str, str]:
    """Type spelling -> type name, for the components of the tree a file sees: the
    ``.qml`` files of its own directory (QML's implicit import) and of each
    directory it imports by path (``import "dir" [as Q]``)."""
    here = os.path.normpath(path.parent)
    seen = {name: name for name in components.get(here, ())}
    for statement in program.named_children:
        target = statement.child_by_field_name("source")
        if statement.type != "ui_import" or _type(target) != "string":
            continue
        directory = os.path.normpath(os.path.join(here, _text(target, source).strip("\"'")))
        alias = statement.child_by_field_name("alias")
        prefix = _text(alias, source) + "." if alias is not None else ""
        seen.update({prefix + name: name for name in components.get(directory, ())})
    return seen


@register_analyzer("qml", supports_max_files=True)
def analyze_qml(
    repo_root: Path, max_files: int | None = None
) -> AnalysisResult:
    """Analyze QML files for components, properties, signals, functions and their calls."""
    from tree_sitter_language_pack import get_parser

    # WI-higap: an edge stamps the run that made it.
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    parser = get_parser("qmljs")
    qml_files = list(find_qml_files(repo_root, max_files=max_files))
    components: dict[str, set[str]] = {}
    for qml_file in qml_files:
        components.setdefault(os.path.normpath(qml_file.parent), set()).add(qml_file.stem)

    for qml_file in qml_files:
        try:
            content = qml_file.read_text(errors="ignore")
        except OSError:  # pragma: no cover
            continue
        path_str = str(qml_file)
        rel_path = str(qml_file.relative_to(repo_root))
        # A file whose reading raises adds nothing: its symbols and edges are
        # gathered on their own and added last.
        with skipping_failed_file(run, rel_path, "symbols") as failure:
            file_symbols: list[Symbol] = []
            # (symbol, the elements enclosing it); ids are minted once the file is
            # scanned, because an element's ``id:`` line may follow its members.
            scoped: list[tuple[Symbol, tuple[_Element, ...]]] = []
            open_elements: list[_Element] = []
            depth = 0

            for line_num, line in enumerate(content.splitlines(), 1):
                match = _match_symbol(line)
                if match is not None:
                    kind, name = match
                    if kind == "id" and open_elements:
                        open_elements[-1].element_id = name
                    scoped.append((Symbol(
                        id=_make_symbol_id(path_str, line_num, name, kind),
                        name=name,
                        kind=kind,
                        language="qml",
                        path=path_str,
                        span=Span(start_line=line_num, end_line=line_num,
                                  start_col=0, end_col=len(line)),
                        origin=PASS_ID,
                        origin_run_id="",
                    ), tuple(open_elements)))
                element = _ELEMENT_RE.match(line)
                if element is not None:
                    open_elements.append(_Element(element.group(2), element.group(1), depth))
                code = _NOT_CODE_RE.sub("", line)
                depth += code.count("{") - code.count("}")
                while open_elements and depth <= open_elements[-1].open_depth:
                    open_elements.pop()

            for sym, chain in scoped:
                sym.stable_id = declared_arity_stable_id(
                    kind=sym.kind, lang="qml", path=rel_path, name=sym.name,
                    qualified_name=".".join((*(e.label for e in chain), sym.name)),
                    arity=None,
                )
                file_symbols.append(sym)

            source = content.encode("utf-8")
            tree = parser.parse(source)
            _stamp_function_shapes(tree.root_node, source, [sym for sym, _ in scoped])
            file_edges = _read_calls(
                tree, source, [sym for sym, _ in scoped],
                _tree_types(qml_file, tree.root_node, source, components), run.execution_id,
            )
            symbols.extend(file_symbols)
            edges.extend(file_edges)
        if failure.failed:
            run.files_skipped += 1

    return AnalysisResult(symbols=symbols, edges=edges, usage_contexts=[], run=run)
