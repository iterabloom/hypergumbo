# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which class's member a C++ call on a receiver reaches: ``p->f()``, ``x.f()``.

THE QUESTION. ``mStream->Close()`` with ``RefPtr<Stream> mStream`` runs
``Stream::Close``: the language calls ``RefPtr``'s ``operator->`` and looks
``Close`` up in what that returns. The written type of the receiver does not
say so, and a class of the tree may be a smart pointer of its own. The
analyzer (``cpp.py``) asks ``CppReceivers`` here, which is the declaration
reader of ``cpp_templates`` (it types an expression from the declarations in
the tree) with what a receiver needs besides:

* ``->`` AND UNARY ``*`` ON A CLASS (``_pointee``). Where the class is
  declared in the tree and declares ``operator->``, what that returns, read in
  terms of the class's own template parameters and followed until it is a raw
  pointer, as the language does. Otherwise ``_POINTERS``, a declared table of
  well-known smart pointers whose headers are usually outside a tree. A class
  in neither is no pointer. ``x.f()`` is always a member of ``x`` itself: the
  smart pointer's own, for a smart pointer.
* WHAT A CALL RETURNS (``_returned``): the declared return type of the member
  or free function a call names, where every declaration that takes the
  arguments agrees on it (``stream()->Close()``, ``p.get()->f()``); for a
  smart pointer of the table, its accessors (``_ACCESSORS``).
* ``auto p = ..`` and a lambda's ``[p = ..]`` with an initializer one of these
  rules types; ``RefPtr{x}``, whose argument says what it points to.
* A VARIABLE AT NAMESPACE SCOPE in the same file, after the function's own
  declarations and the members of its class.
* THE CLASS OF THE CALLER (``scope_meant``): ``using namespace app;`` and then
  ``void Window::Draw() {}`` defines a member of ``app::Window``.

THE MEMBER (``member_on``) is the one the receiver's static type or the
nearest of its bases DECLARES. A class that declares ``f`` ends the search,
whether or not the tree holds a definition of that ``f``: a base's ``f`` is
hidden by it, unless ``using Base::f;`` in that class brings it in: it then
counts beside the class's own, or instead of them where none of those takes the
arguments (``_holding``). What overrides a virtual member is the type
hierarchy's.

THE DESTRUCTORS. ``delete p`` on a raw pointer and ``p->~T()`` run the written
destructor of the class ``p`` points to, else those of the nearest bases that
write one (``destructors_run``). A written destructor runs those of its bases
after its body (``base_destructors``).

A WRONG ANSWER IS WORSE THAN NONE. A type that no declaration read here says
is ``OPAQUE``; two declarations that disagree, two bases that both declare the
member, more declared overloads taking the arguments than the tree defines: no
answer.

BOUNDS, besides those of ``cpp_templates`` (the size of a type, the depth of an
expression, the bases one question visits): a chain of ``operator->``, which
may return its own class, is followed ``_ARROWS`` steps; a chain of ``auto``
variables, each the next one's initializer, ``_AUTOS``; the walk for the
destructors of bases keeps what it has seen and visits ``_BASES``.

WHAT IS NOT READ. The return type of a free function template (what a
factory of ``_FACTORIES`` makes is known by its name) and of a member template
called with its arguments written (``x.f<T>()``), a conversion
(``operator T*``), ``x[i]`` and a container's element, a macro's expansion (a
member that only a macro declares is known by its symbol, ``defined``), a
variable another file declares.
"""
from __future__ import annotations

from bisect import bisect_left
from typing import TYPE_CHECKING, Callable, NamedTuple, Optional, Sequence

from hypergumbo_core.analyze.base import iter_tree, node_text
from hypergumbo_core.analyze.c_family import (
    c_family_function_qualifiers,
    c_family_in_unnamed_namespace,
    c_family_parameters,
)
from hypergumbo_core.member_names import mask_type_arguments, split_outside_arguments

from .cpp_templates import (
    HEADERS,
    OPAQUE,
    ClassRecord,
    CppTemplates,
    CppType,
    Place,
    _declared_type,
    _Instance,
    _members_of,
    _pointing,
    _value,
    _written,
    call_arguments,
    explicit_arguments,
    parse_type,
)

if TYPE_CHECKING:
    import tree_sitter


_ARROWS = 8
_AUTOS = 24
_BASES = 256

#: What ``operator->`` of a well-known smart pointer ``X<T>`` reaches, for a
#: tree that does not declare ``X``: ``*`` a ``T``; ``""`` whatever ``->`` on a
#: ``T`` reaches (``NotNull<RefPtr<T>>``). By the template's last name.
_POINTERS: dict[str, str] = {
    **dict.fromkeys((
        # The standard library and Boost.
        "unique_ptr", "shared_ptr", "auto_ptr", "optional", "scoped_ptr", "intrusive_ptr",
        # Gecko.
        "RefPtr", "nsCOMPtr", "nsRefPtr", "nsAutoPtr", "UniquePtr", "SafeRefPtr", "StaticRefPtr",
        "StaticAutoPtr", "StaticLocalRefPtr", "StaticLocalAutoPtr", "OwningNonNull", "Maybe",
        "WeakPtr", "CheckedUnsafePtr", "nsMainThreadPtrHandle",
        # Chromium, WebKit.
        "scoped_refptr", "raw_ptr", "raw_ref", "Ref",
        # Qt.
        "QSharedPointer", "QScopedPointer", "QPointer",
    ), "*"),
    "NotNull": "", "not_null": "",
}
#: What a well-known smart pointer's own member returns: ``*`` a pointer to
#: ``T``, ``&`` a ``T``, else the template around ``T``.
_ACCESSORS: dict[tuple[str, str], str] = {
    **{(name, "get"): "*" for name, how in _POINTERS.items() if how == "*"},
    ("weak_ptr", "lock"): "std::shared_ptr",
    ("optional", "value"): "&", ("Maybe", "value"): "&", ("Maybe", "ref"): "&", ("Maybe", "ptr"): "*",
    ("NotNull", "get"): "&", ("not_null", "get"): "&", ("SafeRefPtr", "clonePtr"): "SafeRefPtr",
}
#: Factories whose explicit template argument is what they make a smart
#: pointer to, by their last name.
_FACTORIES: dict[str, str] = {
    "make_unique": "std::unique_ptr", "make_shared": "std::shared_ptr",
    "MakeUnique": "UniquePtr", "MakeRefPtr": "RefPtr", "MakeSafeRefPtr": "SafeRefPtr",
    "MakeRefCounted": "scoped_refptr",
}


class Signature(NamedTuple):
    """One declaration of a member or free function: the type it returns, the
    least and most arguments it takes (None: any number), and its ``form``,
    the parameter types and the ``const`` of it as written: two declarations
    of one form are one function, in the branches of an ``#if``."""

    returns: CppType
    least: int
    most: Optional[int]
    form: tuple[str, ...] = ()

    def takes(self, arguments: Optional[int]) -> bool:
        """Whether a call with this many arguments (None: not said) can mean it."""
        return arguments is None or (
            self.least <= arguments and (self.most is None or arguments <= self.most))


class Member(NamedTuple):
    """The member a receiver call names: ``method`` of the class
    ``qualified``; ``overloads`` counts the functions declared that take the
    call's arguments (0: none was read, a macro's or an out-of-class definition);
    ``place`` is the class body, ``binding`` its template arguments."""

    qualified: str
    method: str
    overloads: int
    place: Place
    binding: dict[str, CppType]


def same_but_namespaces(one: Sequence[str], other: Sequence[str]) -> bool:
    """Whether two qualified names, as segments, are one name with a namespace
    of it missing."""
    longer, shorter = sorted((one, other), key=len, reverse=True)
    rest = iter(longer)
    return longer[-1] == shorter[-1] and all(part in rest for part in shorter)


def _last(name: str) -> str:
    return name.rpartition("::")[2]


def _function_declarator(
    node: Optional["tree_sitter.Node"],
) -> tuple[Optional["tree_sitter.Node"], str]:
    """The function declarator a declarator holds, and the marks of the type
    it returns: ``*f()`` returns a pointer."""
    marks = ""
    while node is not None and node.type != "function_declarator":
        if node.type == "pointer_declarator":
            marks += "*"
        elif node.type == "reference_declarator":
            marks += "&"
        else:
            return None, ""
        node = node.child_by_field_name("declarator") or next(
            (c for c in node.named_children if c.type.endswith("declarator")), None)
    return node, marks


def signature_of(
    declaration: "tree_sitter.Node", declarator: Optional["tree_sitter.Node"], source: bytes,
) -> Optional[tuple[str, Signature]]:
    """The name and signature a declaration or definition gives a function;
    None where it declares none. A return type written with a macro the parse
    could not place is ``OPAQUE``."""
    function, marks = _function_declarator(declarator)
    named = function.child_by_field_name("declarator") if function is not None else None
    if function is None or named is None:
        return None
    trailing = next((c for c in function.children if c.type == "trailing_return_type"), None)
    if trailing is not None:
        returns = parse_type(node_text(trailing, source).removeprefix("->"))
    elif any(c.type == "ERROR" and c.start_byte < function.start_byte for c in declaration.children):
        returns = OPAQUE
    else:
        returns = _pointing(_written(declaration, source), marks, False)
    parameters = function.child_by_field_name("parameters")
    listed = [c for c in (parameters.children if parameters is not None else ()) if c.is_named or c.type == "..."]
    listed = [c for c in listed if c.type != "comment" and node_text(c, source) != "void"]
    open_ended = any("variadic" in c.type or c.type == "..." for c in listed)
    least = sum(c.type == "parameter_declaration" for c in listed)
    form = [
        "".join(f"{e.get('type')} {e.get('declarator', '')}".split())
        for e in (c_family_parameters(parameters, source) if parameters is not None else ())]
    return "".join(node_text(named, source).split()), Signature(
        returns, least, None if open_ended else len(listed),
        (*form, "", *c_family_function_qualifiers(declaration, source)))


def _is_const_member(definition: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a function definition is ``f(..) const``."""
    function, _marks = _function_declarator(definition.child_by_field_name("declarator"))
    return function is not None and any(
        c.type == "type_qualifier" and node_text(c, source) == "const" for c in function.children)


def _auto_values(
    declaration: "tree_sitter.Node", source: bytes,
) -> dict[str, Optional["tree_sitter.Node"]]:
    """Each name that ``declaration`` (a statement, or an ``#if`` block of
    them) declares as ``auto p = ..``, ``auto* p = ..``, ``auto& p = ..`` or
    in a lambda's ``[p = ..]``, with the first initializer it is given."""
    found: dict[str, Optional["tree_sitter.Node"]] = {}
    for node in iter_tree(declaration):
        if node.type == "lambda_capture_initializer":
            left = node.child_by_field_name("left")
            if left is not None:
                found.setdefault(node_text(left, source), node.child_by_field_name("right"))
        written = node.child_by_field_name("type") if node.type == "declaration" else None
        if written is None or written.type != "placeholder_type_specifier":
            continue
        value = node.child_by_field_name("value")  # ``if (auto p = ..)``
        for declarator in node.children_by_field_name("declarator"):
            if declarator.type == "init_declarator":
                value = declarator.child_by_field_name("value")
                declarator = declarator.child_by_field_name("declarator") or declarator
            while declarator.type in ("pointer_declarator", "reference_declarator"):
                declarator = declarator.named_children[-1]
            if declarator.type == "identifier":
                found.setdefault(node_text(declarator, source), value)
    return found


class CppReceivers(CppTemplates):
    """The declarations of one run, for the questions of the module
    docstring. ``defined(class, method)`` says whether the run has a symbol
    for that member, a macro's included."""

    def __init__(
        self, scope_of: Callable[["tree_sitter.Node", bytes], list[str]],
        name_of: Callable[["tree_sitter.Node", bytes], Optional[str]],
        defined: Callable[[str, str], bool],
    ) -> None:
        super().__init__(scope_of, name_of)
        self._defined = defined
        self._signatures: dict[ClassRecord, dict[str, list[Signature]]] = {}
        #: ``using Base::f;`` in a class body: ``f`` and the class it names.
        self._brought: dict[ClassRecord, dict[str, CppType]] = {}
        #: The classes of an unnamed namespace of a source file, which no
        #: other file can name.
        self._internal: set[ClassRecord] = set()
        #: The last part of each name some file includes; and for a class or
        #: an alias, once asked, the source files that can name it, and
        #: whether a header can (None: any file can).
        self._included: set[str] = set()
        self._naming: dict[tuple[str, str], Optional[tuple[frozenset[str], bool]]] = {}
        #: A free function's signature, by its name and position.
        self._results: dict[tuple[str, int, int], Signature] = {}
        #: What the free functions of a name return, once asked.
        self._returns: dict[tuple[str, str, int], frozenset[CppType]] = {}
        #: The variables each file declares at namespace scope, by name, with
        #: the place they are declared in.
        self._globals: dict[str, dict[str, set[tuple[CppType, Place]]]] = {}
        #: Where the ``const`` member functions are defined.
        self._const: set[tuple[str, int, int]] = set()
        self._autos = 0
        #: The classes by their last name, and the answers of ``scope_meant``.
        self._by_last_name: dict[str, set[str]] = {}
        self._scopes: dict[tuple[tuple[str, ...], str], tuple[str, ...]] = {}

    # -- the run's declarations, across processes -------------------------

    _DECLARATION_SETS = (*CppTemplates._DECLARATION_SETS, "_const", "_included", "_internal")

    def _init_args(self) -> tuple[object, ...]:
        return (*super()._init_args(), self._defined)

    def _declaration_names(self) -> tuple[str, ...]:
        return (
            *super()._declaration_names(),
            "_signatures", "_brought", "_results", "_by_last_name", "_globals",
        )

    def merge_declarations(self, other: "CppTemplates") -> None:
        """Add ``other``'s declarations, read from files after this one's:
        the base class's, and the signatures, ``using`` members, free
        function results and namespace-scope variables this class reads."""
        assert isinstance(other, CppReceivers)
        super().merge_declarations(other)
        self._signatures.update(other._signatures)
        self._brought.update(other._brought)
        self._results.update(other._results)
        for last, names in other._by_last_name.items():
            self._by_last_name.setdefault(last, set()).update(names)
        for path, declared in other._globals.items():
            mine = self._globals.setdefault(path, {})
            for name, held in declared.items():
                mine.setdefault(name, set()).update(held)

    # -- reading ---------------------------------------------------------

    def read_declarations(self, node: "tree_sitter.Node", source: bytes, path: str) -> None:
        if node.type == "preproc_include":
            written = node.child_by_field_name("path")
            if written is not None:
                self._included.add(node_text(written, source).strip('"<> ').rpartition("/")[2])
            return
        super().read_declarations(node, source, path)
        if node.type == "function_definition" and _is_const_member(node, source):
            self._const.add((path, node.start_point[0] + 1, node.start_point[1]))

    def _read_class(
        self, node: "tree_sitter.Node", source: bytes, path: str, scope: list[str],
    ) -> None:
        super()._read_class(node, source, path, scope)
        body, name = node.child_by_field_name("body"), self._name_of(node, source)
        if body is None or name is None:
            return
        signatures: dict[str, list[Signature]] = {}
        brought: dict[str, CppType] = {}
        for member in _members_of(body):
            if member.type == "using_declaration":
                for named in member.named_children:
                    owner, _colons, of = node_text(named, source).rpartition("::")
                    if owner:
                        brought[of] = parse_type(owner) if of not in brought else OPAQUE
            while member.type == "template_declaration":
                member = member.named_children[-1]
            for declarator in member.children_by_field_name("declarator"):
                read = signature_of(member, declarator, source)
                if read is not None:
                    signatures.setdefault(read[0], []).append(read[1])
        record = self._classes["::".join([*scope, name])][-1]
        self._by_last_name.setdefault(
            split_outside_arguments(name, "::")[-1], set()).add(record.qualified)
        self._signatures[record] = signatures
        self._brought[record] = brought
        if not path.endswith(HEADERS) and c_family_in_unnamed_namespace(node):
            self._internal.add(record)

    def _read_function(
        self, node: "tree_sitter.Node", source: bytes, path: str, scope: list[str],
    ) -> None:
        super()._read_function(node, source, path, scope)
        if any(self._classes_around(node)):
            return
        position = (path, node.start_point[0] + 1, node.start_point[1])
        for declarator in node.children_by_field_name("declarator"):
            read = signature_of(node, declarator, source)
            if read is not None:
                self._results[position] = read[1]
            elif node.type == "declaration":
                self._read_global(node, declarator, source, Place(tuple(scope), path))

    def _read_global(
        self, node: "tree_sitter.Node", declarator: "tree_sitter.Node", source: bytes, place: Place,
    ) -> None:
        """A variable at namespace scope (``static RefPtr<T> sOne;``)."""
        named = declarator
        while named.type in ("init_declarator", "pointer_declarator", "reference_declarator"):
            named = named.child_by_field_name("declarator") or named.named_children[-1]
        if named.type == "identifier":
            name = node_text(named, source)
            held = _declared_type(node, declarator, source)
            self._globals.setdefault(place.path, {}).setdefault(name, set()).add((held, place))

    # -- types -----------------------------------------------------------

    def _look_up(self, name: str, place: Place) -> Optional[tuple[str, str]]:
        """``CppTemplates._look_up``, where a class or an alias that only
        other files can name (``_files_naming``) is not what the name means:
        a ``Helper`` of ``b.cpp`` is not the one ``a.cpp`` has from a library's
        header."""
        found = super()._look_up(name, place)
        if found is not None:
            naming = self._files_naming(*found)
            if naming is not None and place.path not in naming[0] and not (
                naming[1] and place.path.endswith(HEADERS)
            ):
                return "opaque", name
        return found

    def _files_naming(self, kind: str, full: str) -> Optional[tuple[frozenset[str], bool]]:
        """The source files that can name the class or alias ``full``, and
        whether a header can; None for any file. A declaration in a source
        file that no file of the tree includes, or in an unnamed namespace of
        a source file, is that file's own. A header can name the first by a
        ``class Inner;`` (``RefPtr<Inner> mInner;``, whose members the source
        file then calls), and never the second."""
        if (kind, full) not in self._naming:
            own = [
                (r.place.path, r in self._internal) for r in self._classes.get(full, ())
            ] if kind == "type" else [(at.path, False) for _target, at in self._aliases.get(full, ())]
            shared = not own or any(
                path.endswith(HEADERS) or (path.rpartition("/")[2] in self._included and not internal)
                for path, internal in own)
            self._naming[kind, full] = None if shared else (
                frozenset(path for path, _internal in own), not all(internal for _path, internal in own))
        return self._naming[kind, full]

    def type_of(
        self, node: "tree_sitter.Node", place: Place, source: bytes, depth: int = 0,
    ) -> tuple[CppType, bool]:
        if node.type == "new_expression":
            made = self._stated(node.child_by_field_name("type"), place, source)
            return _pointing(made, "*", False), False
        if node.type == "compound_literal_expression":
            made = self._stated(node.child_by_field_name("type"), place, source)
            listed = node.child_by_field_name("value")
            return self._constructed(made, listed.named_children if listed is not None else [], place, source, depth), False
        held, lvalue = super().type_of(node, place, source, depth)
        if node.type == "this" and held != OPAQUE and self._in_const_member(node, source):
            held = held._replace(const=True)
        return held, lvalue

    def _variable(self, node: "tree_sitter.Node", place: Place, source: bytes) -> CppType:
        held = super()._variable(node, place, source)
        name = node_text(node, source)
        declaration = self._declared_before(node, name, source)
        if held != OPAQUE:
            if declaration is None and not held.marks and self._in_const_member(node, source):
                return held._replace(const=True)  # a member, of a const object
            return held
        if declaration is not None:
            held_in, at = declaration
            child = held_in.first_child_for_byte(at) if self._autos < _AUTOS else None
            value = self._auto_value(child, name, source) if child is not None else None
            if value is None:
                return OPAQUE
            self._autos += 1
            try:
                return _value(self.type_of(value, place, source)[0])
            finally:
                self._autos -= 1
        own = self._own_class(place)
        if own is not None and self._declaring(CppType(own), lambda r: name in r.fields):
            return OPAQUE  # a member whose type is not read hides the rest
        supplied = {
            self._canonical(written, at) for written, at in self._globals.get(place.path, {}).get(name, ())
        }
        return supplied.pop() if len(supplied) == 1 else OPAQUE

    def _auto_value(
        self, declaration: "tree_sitter.Node", name: str, source: bytes,
    ) -> Optional["tree_sitter.Node"]:
        """The initializer that ``declaration`` gives ``name`` (``_auto_values``)."""
        if declaration.id not in self._initializers:
            self._initializers[declaration.id] = _auto_values(declaration, source)
        return self._initializers[declaration.id].get(name)

    def _in_const_member(self, node: "tree_sitter.Node", source: bytes) -> bool:
        function = next(
            (a for a in self._around(node, source) if a.type == "function_definition"), None)
        return function is not None and _is_const_member(function, source)

    def _declared_before(
        self, node: "tree_sitter.Node", name: str, source: bytes,
    ) -> Optional[tuple["tree_sitter.Node", int]]:
        """What declares ``name`` nearest before ``node`` in the function
        around it: a syntax node that ``_blocks_around`` read, and where the
        child of it that declares the name starts."""
        for block, start in self._blocks_around(node, source):
            declared = block.types.get(name, [])
            before = bisect_left(declared, start, key=lambda d: d[0])
            if before:
                return block.node, declared[before - 1][0]
        return None

    def _pointee(self, held: CppType) -> CppType:
        """What ``->`` and unary ``*`` on a value of type ``held`` reach."""
        for _step in range(_ARROWS):
            if held == OPAQUE or held.marks:
                return super()._pointee(held)
            returned = self._result(held, "operator->", 0)
            if returned is not None and returned != OPAQUE:
                held = _value(returned)
                continue
            how = _POINTERS.get(_last(held.name))
            if how is None or not held.args:
                return OPAQUE
            if how:
                return held.args[0]
            held = _value(held.args[0])
        return OPAQUE

    def _constructed(
        self, of: CppType, arguments: list["tree_sitter.Node"], place: Place, source: bytes, depth: int,
    ) -> CppType:
        """The type of ``X{..}`` and ``X(..)``: ``X``, and for ``RefPtr{x}``
        the smart pointer to what ``x`` points to."""
        if of.args is not None or _POINTERS.get(_last(of.name)) != "*" or not arguments:
            return of
        pointee = self._pointee(_value(self.type_of(arguments[0], place, source, depth + 1)[0]))
        return of._replace(args=(pointee,)) if pointee != OPAQUE else OPAQUE

    def _has(self, record: ClassRecord, name: str) -> bool:
        """Whether ``record`` itself has a member of this name, which hides
        its bases'. ``using Base::f;`` is no member of its own
        (``_holding``)."""
        return name in self._signatures[record] or name in record.fields or (
            self._defined(record.qualified, name))

    def _holding(
        self, owner: CppType, method: str, arguments: Optional[int],
    ) -> list[_Instance]:
        """The classes whose ``method`` a call on ``owner`` may run: the
        nearest that has it, and, where ``using Base::f;`` in that class
        brings in another's, that one's beside its own or, when none of its
        own takes the arguments, instead."""
        found: list[_Instance] = []
        for _step in range(_ARROWS):
            here = self._declaring(
                owner, lambda r: self._has(r, method) or method in self._brought[r])
            if here is None:
                break
            own = self._signatures[here.record].get(method)
            brought = self._brought[here.record].get(method)
            if brought is None or (own is None and self._has(here.record, method)):
                return [*found, here]
            if any(s.takes(arguments) for s in own or ()):
                found.append(here)
            owner = self._closed(self._canonical(brought, here.record.inside()), here.binding)
        return found

    def _result(self, owner: CppType, method: str, arguments: int) -> Optional[CppType]:
        """What ``owner``'s ``method`` returns; None where no class of the
        tree says that ``owner`` has it, ``OPAQUE`` where its declarations
        disagree. ``get()`` and ``const T* get() const`` agree on ``T*``."""
        holding = self._holding(owner, method, arguments)
        if not holding:
            return None
        results = {
            self._closed(self._canonical(s.returns, found.record.inside()), found.binding)
            for found in holding
            for s in self._signatures[found.record].get(method, ()) if s.takes(arguments)
        }
        if len(results) > 1:
            results = {r._replace(const=False) for r in results}
        return results.pop() if len(results) == 1 else OPAQUE

    def _call_type(
        self, node: "tree_sitter.Node", place: Place, source: bytes, depth: int,
    ) -> tuple[CppType, bool]:
        held, lvalue = super()._call_type(node, place, source, depth)
        if held == OPAQUE:
            held = self._returned(node, place, source, depth)
            lvalue = held.marks.endswith("&")
        return held, lvalue

    def _returned(
        self, call: "tree_sitter.Node", place: Place, source: bytes, depth: int,
    ) -> CppType:
        """The declared return type of the function ``call`` names."""
        function = call.child_by_field_name("function")
        arguments = len(call_arguments(call))
        if function is None:  # pragma: no cover - the grammar gives a call one
            return OPAQUE
        if function.type == "field_expression":
            named = function.child_by_field_name("field")
            owner = self._receiver(function, place, source, depth)
            if owner == OPAQUE or named is None or named.type != "field_identifier":
                return OPAQUE
            method = node_text(named, source)
            returned = self._result(owner, method, arguments)
            if returned is None or returned == OPAQUE:
                return self._accessed(owner, method)
            return returned
        name = "".join(mask_type_arguments(node_text(function, source)).split())
        plain = name.partition("<")[0]
        made = plain if _last(plain) in _POINTERS else _FACTORIES.get(_last(plain))
        own = self._own_class(place) if "::" not in plain else None
        hidden = own is not None and self._declaring(
            CppType(own), lambda r: self._has(r, plain)) is not None
        explicit = explicit_arguments(call, source)
        if explicit:
            of = self._closed(self._canonical(parse_type(explicit[0]), place), {})
            known = made is not None and of != OPAQUE and not hidden
            return CppType(made or "", (of,)) if known else OPAQUE
        if function.type == "identifier":
            if self._declared_before(function, name, source) is not None:
                return OPAQUE  # a local that can be called
            if own is not None and hidden:
                return self._result(CppType(own), name, arguments) or OPAQUE
        elif function.type != "qualified_identifier":
            return OPAQUE
        else:
            owner_text, _separator, method = name.rpartition("::")
            owner = self._closed(self._canonical(parse_type(owner_text), place), {})
            returned = self._result(owner, method, arguments) if owner != OPAQUE else None
            if returned is not None:
                return returned
        results = {
            result for full in self._functions_meant(name.removeprefix("::"), place, [])
            for result in self._returned_by(full, place.path, arguments)
        }
        if not results and plain == made and arguments == 1:
            # No function of this name: ``RefPtr(p)`` constructs one.
            return self._constructed(CppType(made), call_arguments(call), place, source, depth)
        return results.pop() if len(results) == 1 else OPAQUE

    def _returned_by(self, full: str, path: str, arguments: int) -> frozenset[CppType]:
        """What the free functions of this full name that the file ``path``
        can name and that take so many arguments return. Read once for a
        name: each file of a tree may declare one."""
        asked = full, self._file_of(full, path), arguments
        if asked not in self._returns:
            self._returns[asked] = frozenset(
                self._canonical(self._results[f.position].returns, f.place)
                for f in self._functions_seen(full, path)
                if not f.variables and f.takes(arguments) and f.position in self._results
            )
        return self._returns[asked]

    @staticmethod
    def _accessed(owner: CppType, method: str) -> CppType:
        """What a smart pointer of the table returns from its own member."""
        how = _ACCESSORS.get((_last(owner.name), method))
        if how is None or not owner.args:
            return OPAQUE
        if how in ("*", "&"):
            return _pointing(owner.args[0], how, False)
        return CppType(how, owner.args[:1])

    # -- questions -------------------------------------------------------

    def _receiver(
        self, function: "tree_sitter.Node", place: Place, source: bytes, depth: int = 0,
    ) -> CppType:
        """The class a member access looks its member up in: the receiver's
        own for ``.``, what it points to for ``->``."""
        receiver = function.child_by_field_name("argument")
        if receiver is None:  # pragma: no cover - the grammar gives one
            return OPAQUE
        held = _value(self.type_of(receiver, place, source, depth)[0])
        if any(c.type == "->" for c in function.children):
            held = _value(self._pointee(held))
        return OPAQUE if held.marks or held.name.startswith("$") else held

    def scope_meant(self, scope: tuple[str, ...], path: str) -> tuple[str, ...]:
        """The full scope of a member defined in ``scope`` as its file writes
        it: the class the name means there, through the file's
        using-directives; else the one class whose name is this one with a
        namespace more, which parse recovery lost; else ``scope`` as it is (a
        namespace, a class outside the tree, one that lost its own namespace:
        ``_own_class``)."""
        written = "::".join(scope)
        if not scope or written in self._classes:
            return scope
        if (scope, path) not in self._scopes:
            found = self._find(written, Place((), path))
            near = {
                name for name in self._by_last_name.get(scope[-1], ())
                if len(full := split_outside_arguments(name, "::")) > len(scope)
                and same_but_namespaces(full, scope)
            }
            meant = found[1] if found is not None and found[1] in self._classes else (
                near.pop() if len(near) == 1 else written)
            self._scopes[scope, path] = tuple(split_outside_arguments(meant, "::"))
        return self._scopes[scope, path]

    def receiver(self, call: "tree_sitter.Node", place: Place, source: bytes) -> CppType:
        """The class the member call ``call`` looks its member up in, ``const``
        for a const object; ``OPAQUE`` when no declaration read here says."""
        function = call.child_by_field_name("function")
        return self._receiver(function, place, source) if function is not None else OPAQUE

    def member_on(self, owner: CppType, method: str, arguments: Optional[int]) -> Optional[Member]:
        """The member ``method`` a value of class ``owner`` has."""
        if owner == OPAQUE:
            return None
        if self._instantiate(owner) is None:
            # Declared without a body: a member the tree defines is its own.
            if owner.name in self._types and owner.args is None and (
                owner.name not in self._classes and self._defined(owner.name, method)
            ):
                return Member(owner.name, method, 0, Place((), ""), {})
            return None
        holding = self._holding(owner, method, arguments)
        if not holding:
            return None
        record, binding = holding[0].record, holding[0].binding
        if method in record.fields:
            return None  # the function object a data member holds
        table = self._tables().get(record.template)
        if table is not None and method in table.members:
            return None  # specialized alone: ``CppTemplates.member_called`` says
        return Member(record.qualified, method, len({
            s.form for found in holding for s in self._signatures[found.record].get(method, ())
            if s.takes(arguments)
        }), record.inside(), binding)

    def own_member(self, place: Place, name: str, arguments: Optional[int]) -> Optional[Member]:
        """The member a bare ``name(..)`` or ``this->name(..)`` in ``place``
        names: of the caller's class or the nearest base that declares it."""
        own = self._own_class(place)
        return self.member_on(CppType(own), name, arguments) if own is not None else None

    def brought_in(self, place: Place, name: str, arguments: Optional[int]) -> Optional[Member]:
        """``own_member``, where ``using Base::name;`` in the nearest class
        that has the name is what makes it the one a call there runs."""
        own = self._own_class(place)
        nearest = self._declaring(
            CppType(own), lambda r: name in self._brought[r]) if own is not None else None
        member = self.own_member(place, name, arguments) if nearest is not None else None
        brought = member is not None and nearest is not None and (
            member.qualified != nearest.record.qualified)
        return member if brought else None

    def is_const(self, position: tuple[str, int, int]) -> bool:
        """Whether the function defined there is ``f(..) const``."""
        return position in self._const

    def exactly_takes(
        self, member: Member, parameters: list[str], arguments: list["tree_sitter.Node"],
        place: Place, source: bytes,
    ) -> bool:
        """Whether each argument's declared type IS its parameter's, reference
        and top-level ``const`` aside: the overload C++ prefers to one that
        needs a conversion. False where a type is not known, and for an
        argument taken by ``...``; a parameter left out has a default."""
        for written, argument in zip(parameters, arguments, strict=False):
            wanted = _value(self._closed(
                self._canonical(parse_type(written), member.place), member.binding))
            given = _value(self.type_of(argument, place, source)[0])
            if OPAQUE in (wanted, given):
                return False
            if not wanted.marks:
                wanted, given = wanted._replace(const=False), given._replace(const=False)
            if wanted != given:
                return False
        return True

    def declares_type(self, name: str) -> bool:
        """Whether the tree declares a type of this qualified name."""
        return name in self._types

    def destructors_run(
        self, node: "tree_sitter.Node", place: Place, source: bytes,
    ) -> list[Member]:
        """The written destructors that ``delete p`` or ``p->~T()`` runs
        first: the class's own, or, for a class that writes none, those of
        the nearest bases that write one (its implicit destructor runs each).
        None where the declared type of ``p`` is not a raw pointer to a class
        the tree declares, or ``~T`` does not name that class."""
        if node.type == "delete_expression":
            held = _value(self.type_of(node.named_children[-1], place, source)[0])
            return self.destructors_of(held._replace(marks="")) if held.marks == "*" else []
        function = node.child_by_field_name("function")
        if function is None or function.type != "field_expression":
            return []
        named = function.child_by_field_name("field")
        owner = self._receiver(function, place, source)
        if named is None or named.type != "destructor_name" or (
            node_text(named, source) != f"~{_last(owner.name)}"
        ):
            return []
        return self.destructors_of(owner)

    def destructors_of(self, owner: CppType) -> list[Member]:
        """``destructors_run`` for an object of class ``owner``."""
        found: list[Member] = []
        pending, seen = [owner], {owner}
        while pending:
            at = pending.pop()
            made = self._instantiate(at)
            if made is None or made.sure is False:
                own = self.member_on(at, f"~{_last(at.name)}", 0) if made is None else None
                found += [own] if own is not None else []
                continue
            record, name = made.record, f"~{_last(made.record.template)}"
            if self._has(record, name):
                found.append(Member(record.qualified, name, 1, record.inside(), made.binding))
                continue
            bases = {
                self._closed(self._canonical(b, record.place), made.binding) for b in record.bases}
            pending.extend(bases - seen)
            seen |= bases
            if len(seen) > _BASES:
                return []
        return sorted(found, key=lambda m: m.qualified)

    def base_destructors(self, owner: str, name: str) -> list[Member]:
        """The written destructors that ``name``, the destructor of the class
        ``owner``, runs when its body is done: its bases', one by one. None
        for a ``~T`` that the parse put in another class."""
        records = self._classes.get(owner, [])
        if len(records) != 1 or name != f"~{_last(records[0].template)}":
            return []
        [record] = records
        return [
            member for base in record.bases
            for member in self.destructors_of(self._canonical(base, record.place))
        ]
