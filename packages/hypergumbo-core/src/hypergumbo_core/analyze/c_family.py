# SPDX-License-Identifier: AGPL-3.0-or-later
"""The C-family declarator walk: where a C, C++ or CUDA definition names itself.

Why this lives in ``hypergumbo-core``
-------------------------------------
Three analyzers in two packages read a ``function_definition``'s name from the
same tree-sitter shape: ``c.py`` and ``cpp.py`` in ``hypergumbo-lang-mainstream``
and ``cuda.py`` in ``hypergumbo-lang-common`` (tree-sitter-cuda extends
tree-sitter-cpp, so the declarator nodes and their ``declarator`` fields are the
same). WI-saduj wrote the walk into ``c.py`` and shared it with ``cpp.py``, but
``hypergumbo-lang-common`` cannot import ``hypergumbo-lang-mainstream``, so CUDA
kept a reader that looked for a ``function_declarator`` as a DIRECT child of the
definition: every CUDA function returning a pointer (``float *f()``) got no
symbol and every call in it was dropped (WI-fohuh). One walk in the package all
three can reach is the cure; ``c.py``, ``cpp.py`` and ``cuda.py`` now import it
from here, as does ``objc.py`` (for its C functions).

How it works
------------
:func:`c_family_declarator` follows the definition's ``declarator`` field, and
the unnamed inner declarator of the wrappers that have no such field
(``parenthesized_declarator``, C++'s ``reference_declarator``), until a node
that is not a declarator: the name. The INNERMOST ``function_declarator`` on the
way is the function's own (``int (*f(void))(int)`` puts it inside the
declarator of the pointer the function returns). It counts the
``pointer_declarator`` levels of the return type and whether an outer
``function_declarator`` wraps the function's own (a function returning a
function pointer, whose return type is spelled around the name).

What it refuses
---------------
A ``function_declarator`` whose declarator is DIRECTLY another one names no
function: C has no function returning a function, so a real nested one always
has a ``parenthesized_declarator`` between. That shape is a macro tree-sitter
cannot expand -- ``int PFX(cpu_test)(void)`` (x265), ``LUALIB_API int
(luaL_loadstring) (...)`` read as a function named ``int`` -- and the walk
returns no declarator rather than let a caller mint a symbol named after the
macro. Calls inside such a definition are anchored by the caller's rule for an
unnamed definition (``hypergumbo_core.analyze.edge_source``), never on an
invented name.

A second rule refuses a ``parameter_list`` that is a macro call's argument
list (:func:`c_family_is_macro_argument_list`): parse recovery left a
number, string or character literal where a parameter must be, and no
parameter is a literal. ``c.py`` mints no prototype, and ``cuda.py`` no
function, from such a list.

The parameters, too
-------------------
The same declarator holds the function's ``parameter_list``, and the
C-family analyzers that have overloads to tell apart (``cpp.py``, CUDA, GLSL,
HLSL) need it twice: as ``meta["parameters"]``, the declared home of the
arity fact that overload selection reads (WI-hilum), and as the identity
input that tells same-name overloads apart (WI-tusad:
``overload_arity.declared_arity_stable_id``, whose typed tier hashes the
parameter types, since ``f(int)`` / ``f(float)`` tie on the count alone).
``c.py`` reads neither, since C has no overloading.
``compute_stable_id`` looks for the list as a DIRECT child of the definition
and never finds it here, so it hashed ``param_count 0`` for every C-family
overload. :func:`c_family_parameter_list` finds it through
:func:`c_family_declarator`, and :func:`c_family_parameters` turns it into
``parameter_entry`` records. An entry's ``type`` is the text before the
declarator, a type NAME other readers compare; the marks the declarator
adds (``*``, ``&``, ``&&``, ``[3]``, a function-pointer shape, a ``const``
inside it) are written beside it, the name cut out
(:func:`c_family_parameter_declarator`), and the stable id hashes both:
until scheme v20 ``f(int)`` / ``f(int*)`` tied (WI-pohom-turot). They
began in ``cpp.py``; CUDA, GLSL and HLSL share the grammar shape
(tree-sitter-cuda and tree-sitter-hlsl extend tree-sitter-cpp,
tree-sitter-glsl extends tree-sitter-c) and cannot import
``hypergumbo-lang-mainstream``, so they live here, with
:func:`c_family_scope_chain`, the enclosing namespaces and classes an
inline member's identity needs beside its bare name (and, on request, the
enclosing functions a block-scope declaration's identity needs).
A C++ member function's cv- and ref-qualifiers (``const``, ``volatile``,
``&``, ``&&``) are identity input too: :func:`c_family_function_qualifiers`
reads them, sorted, off the function's own declarator for ``cpp.py`` and
CUDA, so ``T& data()`` and ``const T& data() const`` hash apart.

Other shared readers
--------------------
:func:`c_family_is_static` says whether a definition or declaration carries
the ``static`` storage-class specifier; the caller says what it means
(internal linkage, or a member with no ``this``). :func:`c_family_reparse`
keeps the parse of a respelled source only when it has strictly fewer ERROR
and MISSING nodes than the original; ``cpp.py`` (class macros) and
``objc.py`` (members under ``#ifdef``) use it.

Preprocessor branches
---------------------
:func:`c_family_open_guards` names the ``#if`` / ``#ifdef`` / ``#ifndef`` /
``#elif`` / ``#else`` branches open at a declaration, as Swift's ``#if``
branches are named (WI-sifar): ``#ifdef A``, ``#if B #elif C``, ``#if B
#else``, each as written in canonical spacing, not evaluated.
``c_family_scope_chain(guards=True)`` (and ``cpp.py``'s own chain) puts each
at the level it opens in, so two alternatives of one declaration hash apart.
The branches are read off the directive tokens in source order, not off the
tree's nesting, which tree-sitter's error recovery bends (``#ifdef
__cplusplus extern "C" { #endif``); a whole-file include guard is left out.
C# (whose ``#if`` / ``#elif`` / ``#else`` / ``#endif`` are tokens of the same
names) and Pascal (``{$IFDEF X}`` ... ``{$ENDIF}``, one ``pp`` token each:
:func:`_pascal_guard_event`) read their branches through the same reader
(WI-zisam, owner decision C2).

Function values
---------------
A function named as a VALUE (META-mino) -- a pointer initialiser
(``int (*g)(void) = f;``), an assignment (``h = f;``), a return operand, a
designated or positional aggregate element (``{ .run = f }``, ``{ "n", f }``)
-- is how C-family code builds callbacks and dispatch tables.
:func:`c_family_is_value_operand` says whether an identifier stands in one of
those places; a call's callee, a call ARGUMENT (each analyzer's own
``function_pointer_arg`` arm), an assignment's target and an operand of an
operator are not. :func:`c_family_array_declarator` finds the array an
``init_declarator`` declares through the wrappers an array of function
POINTERS adds (``int (*t[])(void)`` is function_declarator ->
parenthesized_declarator -> pointer_declarator -> array_declarator), so a
dispatch-table pass sees ``{ f }`` there as it sees a struct array's.
:func:`c_family_declares_local` says whether a name in one of those places is
instead a VARIABLE of the translation unit -- a parameter, local, enumerator,
template parameter or range-for variable of the enclosing function, or a
file-scope variable of the file (:func:`c_family_file_scope_variables`, which
a caller computes once per file). The bare-value arms of ``c.py`` and
``cpp.py`` ask it before they emit a ``references`` edge; without it, a use
of zstd's file-scope ``static const size_t ZSTD_frameHeaderSize`` would be
taken for the ``ZSTD_frameHeaderSize()`` defined in another file.

C linkage
---------
``extern "C"`` gives a C++ or CUDA function an unmangled name so that code
outside the program can call it: a C API, a plugin entry point, a
foreign-function binding. Nothing in the tree has to call such a function, so
it is public API. :func:`c_family_has_c_linkage` reads the linkage where the
DEFINITION is written, and ``cpp.py`` and ``cuda.py`` set
``Symbol.is_exported`` from it. A function outside such a block stays
unobserved: its definition says nothing about who may call it.
"""
from __future__ import annotations

import re
import threading
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Iterable, NamedTuple, Optional

from .. import kept_work
from ..overload_arity import declared_arity_of_entries, parameter_entry
from .base import iter_tree, layout_free, without_comments

if TYPE_CHECKING:
    import tree_sitter


class CFamilyDeclarator(NamedTuple):
    """What a C/C++ definition's declarator chain says about the function.

    ``function_declarator`` holds the function's OWN parameter list; ``name`` is
    the leaf naming it (``identifier``, and in C++ also ``qualified_identifier``,
    ``field_identifier``, ``operator_name``, ``destructor_name``,
    ``template_function`` or ``operator_cast``); ``returns_function`` is True when
    a second, OUTER ``function_declarator`` wraps it, i.e. the function returns a
    function pointer; ``pointer_depth`` counts the ``pointer_declarator`` levels
    of the return type. Both nodes are None for a macro-call-shaped declarator,
    which names no function (:func:`c_family_declarator`).
    """

    function_declarator: Optional["tree_sitter.Node"]
    name: Optional["tree_sitter.Node"]
    returns_function: bool
    pointer_depth: int


#: Declarator wrappers between an ``init_declarator`` and the array it declares.
_ARRAY_WRAPPERS: frozenset[str] = frozenset({
    "function_declarator", "parenthesized_declarator", "pointer_declarator",
})

#: Parents under which an expression is a VALUE, and the field that holds it
#: (``None``: any named child).
_VALUE_PARENTS: dict[str, Optional[str]] = {
    "init_declarator": "value",
    "initializer_pair": "value",
    "assignment_expression": "right",
    "return_statement": None,
    "initializer_list": None,
}


class CFamilyAncestors:
    """The nodes around a node of one syntax tree, the nearest first.

    tree-sitter finds a node's ``parent`` by a walk down from the root, so a
    climb by ``parent`` costs the square of the node's depth, and one from
    each call of a chain of them (``a << b() << ..``, ``else if``) the cube of
    the chain's length. This is the one walk down, kept for the last node
    asked about: an analyzer asks several things of one call."""

    def __init__(self, root: "tree_sitter.Node") -> None:
        self._root = root
        self._asked: Optional["tree_sitter.Node"] = None
        self._found: list["tree_sitter.Node"] = []

    def __call__(self, node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
        if node != self._asked:
            found: list["tree_sitter.Node"] = []
            around: Optional["tree_sitter.Node"] = self._root
            while around is not None and around.id != node.id:
                found.append(around)
                around = around.child_with_descendant(node)
            found.reverse()
            self._asked, self._found = node, found
        return self._found


def c_family_root(node: "tree_sitter.Node") -> "tree_sitter.Node":
    """The root of the tree ``node`` is in."""
    while node.parent is not None:
        node = node.parent
    return node


def c_family_around(
    node: "tree_sitter.Node", ancestors: Optional[CFamilyAncestors] = None,
) -> Iterable["tree_sitter.Node"]:
    """The nodes around ``node``, the nearest first: from ``ancestors`` (of its
    tree) when the caller has it, else by a climb."""
    if ancestors is not None:
        yield from ancestors(node)
        return
    while (parent := node.parent) is not None:
        yield parent
        node = parent


def c_family_array_declarator(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The ``array_declarator`` a declarator declares, through function,
    parenthesized and pointer wrappers; None for anything else."""
    current: Optional["tree_sitter.Node"] = node
    while current is not None and current.type in _ARRAY_WRAPPERS:
        current = current.child_by_field_name("declarator") or next(
            (c for c in current.named_children
             if c.type == "array_declarator" or c.type in _ARRAY_WRAPPERS),
            None)
    return current if current is not None and current.type == "array_declarator" else None


def c_family_is_value_operand(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` (an identifier or qualified identifier) is an expression
    whose VALUE is taken: an initialiser, an assignment's right side, a return
    operand or an aggregate element -- not a callee, an argument, a target or
    an operator's operand."""
    parent = node.parent
    if parent is None or parent.type not in _VALUE_PARENTS:
        return False
    field = _VALUE_PARENTS[parent.type]
    if field is None:
        return node.is_named
    if parent.type == "assignment_expression":
        # ``x += f`` is arithmetic on ``f``, not storing it (zstd's
        # ``ip += ZSTD_frameHeaderSize``); only plain ``=`` stores a value.
        operator = parent.child_by_field_name("operator")
        if operator is None or operator.type != "=":
            return False
    value = parent.child_by_field_name(field)
    return value is not None and value.id == node.id


def _declared_identifier(declarator: Optional["tree_sitter.Node"]) -> Optional["tree_sitter.Node"]:
    """The identifier node a (possibly wrapped) declarator declares, else None."""
    current = declarator
    while current is not None and current.type != "identifier":
        nxt = current.child_by_field_name("declarator")
        if nxt is None:
            nxt = next((c for c in current.named_children if c.type.endswith("declarator")
                        or c.type == "identifier"), None)
        current = nxt
    return current


def _declared_name(declarator: Optional["tree_sitter.Node"], source: bytes) -> Optional[str]:
    """The identifier a (possibly wrapped) declarator declares, else None."""
    ident = _declared_identifier(declarator)
    return source[ident.start_byte:ident.end_byte].decode("utf-8", "replace") if ident else None


def c_family_declares_local(
    node: "tree_sitter.Node",
    name: str,
    source: bytes,
    file_scope_vars: Optional[frozenset[str]] = None,
    ancestors: Optional[CFamilyAncestors] = None,
) -> bool:
    """Whether ``name`` at ``node`` is a VARIABLE of this translation unit, not
    the function of that name elsewhere: a parameter, local or enumerator of
    the enclosing function, or a file-scope variable of this file (zstd's
    ``static const size_t ZSTD_frameHeaderSize = 4;`` in zstd_v01.c beside a
    ``ZSTD_frameHeaderSize()`` in zstd_decompress.c). ``file_scope_vars`` is
    :func:`c_family_file_scope_variables` of ``node``'s tree, when the caller
    has it; otherwise it is computed here; ``ancestors`` is of that tree."""
    if file_scope_vars is None:
        file_scope_vars = c_family_file_scope_variables(c_family_root(node), source)
    if name in file_scope_vars:
        return True
    function = next(
        (a for a in c_family_around(node, ancestors) if a.type == "function_definition"), None)
    return function is not None and name in _names_of_a_function(function, source)


@lru_cache(maxsize=8)
def _names_of_a_function(function: "tree_sitter.Node", source: bytes) -> frozenset[str]:
    """The names a function definition declares, for
    :func:`c_family_declares_local`: its parameters, locals and enumerators.
    Read once for a function, whose every call asks."""
    names: set[Optional[str]] = set()
    stack = [function]
    # A C++ template's parameters sit outside the definition it declares
    # (``template<int size> void f(...) { dst += size; }``, x265).
    template = function.parent
    while template is not None and template.type == "template_declaration":
        params = template.child_by_field_name("parameters")
        if params is not None:
            stack.append(params)
        template = template.parent
    while stack:
        current = stack.pop()
        if current.type in (
            "parameter_declaration", "declaration",
            "optional_parameter_declaration",
            # C++ ``for (auto const& x : xs)`` declares ``x`` in the loop.
            "for_range_loop",
        ):
            for declarator in current.children_by_field_name("declarator"):
                names.add(_declared_name(declarator, source))
        elif current.type == "enumerator":
            # ``enum { empty, full } state = empty;`` in the function (apt).
            names.add(_declared_name(current.child_by_field_name("name"), source))
        stack.extend(current.named_children)
    return frozenset(name for name in names if name is not None)


def c_family_file_scope_variables(root: "tree_sitter.Node", source: bytes) -> frozenset[str]:
    """The names declared as VARIABLES (not function prototypes) outside every
    function and class in a translation unit. Computed once per file by a
    caller that asks :func:`c_family_declares_local` about many names."""
    names: set[str] = set()
    defined: set[str] = set()
    stack = [root]
    while stack:
        current = stack.pop()
        if current.type == "function_definition":
            # A name this file DEFINES is a function whatever its other
            # declarations look like: zstd's ``void *myalloc _Z_OF((...));``
            # (a macro-wrapped prototype) reads as a variable.
            leaf = c_family_declarator(current).name
            if leaf is not None:
                defined.add(source[leaf.start_byte:leaf.end_byte].decode("utf-8", "replace"))
            continue  # its locals are not file scope
        if current.type in ("class_specifier", "struct_specifier"):
            continue  # a member: not file scope
        if current.type == "declaration":
            for declarator in current.children_by_field_name("declarator"):
                # A FUNCTION is declared when the name's own parent is a
                # function_declarator: ``void *f(void)`` (pointer return) is
                # one, ``void *(*f)(void)`` (a function POINTER) is a variable.
                ident = _declared_identifier(declarator)
                if ident is not None and (
                    ident.parent is None or ident.parent.type != "function_declarator"
                ):
                    names.add(source[ident.start_byte:ident.end_byte].decode("utf-8", "replace"))
            continue
        stack.extend(current.named_children)
    return frozenset(names - defined)


def _is_declarator_or_name(node_type: str) -> bool:
    """A node a declarator wrapper can hold as its inner declarator. The rest of
    its named children are modifiers (``ms_call_modifier``, attributes)."""
    return node_type.endswith(("declarator", "identifier")) or node_type in (
        "operator_name", "destructor_name", "template_function", "operator_cast",
    )


def _is_macro_call_name(function_declarator: "tree_sitter.Node") -> bool:
    """Whether a ``function_declarator`` directly wraps another (see
    :func:`c_family_declarator`): the outer one is a macro call's argument list."""
    inner = function_declarator.child_by_field_name("declarator")
    return inner is not None and inner.type == "function_declarator"


def c_family_declarator(node: "tree_sitter.Node") -> CFamilyDeclarator:
    """Walk a ``function_definition``'s declarator chain down to the name.

    WI-saduj. The name of a C or C++ function can sit at any depth: ``char **f()``
    nests two ``pointer_declarator`` s, ``int *&f()`` (C++) a pointer and a
    ``reference_declarator``, ``int (f)(int)`` a ``parenthesized_declarator``, and
    a function returning a function pointer, ``int (*f(void))(int)``, puts its own
    ``function_declarator`` INSIDE the declarator of the pointer it returns, under
    an outer one holding the returned pointer's parameters. The previous readers
    descended exactly one ``pointer_declarator``, so every deeper shape got no
    symbol and every call in it was left unemitted (crun's ``char
    **read_dir_entries``). See the module docstring for the walk and for the
    macro-call shape it refuses.
    """
    function_declarator = None
    outer_functions = 0
    pointers = 0
    pointers_at_function = 0
    current = node.child_by_field_name("declarator")
    while current is not None and current.type.endswith("_declarator"):
        if current.type == "function_declarator":
            if _is_macro_call_name(current):
                return CFamilyDeclarator(None, None, False, 0)
            if function_declarator is not None:
                outer_functions += 1
            function_declarator = current
            pointers_at_function = pointers
        elif current.type == "pointer_declarator":
            pointers += 1
        inner = current.child_by_field_name("declarator")
        if inner is None:
            inner = next(
                (c for c in current.named_children if _is_declarator_or_name(c.type)),
                None,
            )
        current = inner
    if function_declarator is None:
        return CFamilyDeclarator(None, current, False, 0)
    return CFamilyDeclarator(
        function_declarator, current, outer_functions > 0, pointers_at_function,
    )


def _own_function_declarator(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The declarator holding a function's OWN parameter list, or None: its
    ``function_declarator`` at any depth (:func:`c_family_declarator`), or,
    for a C++ conversion operator (``operator bool() const``), which has
    none, the ``operator_cast``'s abstract one."""
    shape = c_family_declarator(node)
    declarator = shape.function_declarator
    if declarator is None and shape.name is not None:
        declarator = next(
            (n for n in iter_tree(shape.name) if n.type == "abstract_function_declarator"),
            None,
        )
    return declarator


def c_family_is_static(declaration: "tree_sitter.Node", source: bytes) -> bool:
    """Whether ``declaration`` (a definition or a declaration node) carries
    the ``static`` storage-class specifier. What ``static`` means is the
    caller's to say: internal linkage at file or namespace scope, a class
    member that takes no ``this``."""
    return any(
        child.type == "storage_class_specifier"
        and source[child.start_byte:child.end_byte].strip() == b"static"
        for child in declaration.children
    )


#: The children that name a ``namespace_definition``; one with none is unnamed.
_NAMESPACE_NAMES: frozenset[str] = frozenset({
    "namespace_identifier", "nested_namespace_specifier", "identifier",
})

#: A class body: a member function, a constructor included (its name is a plain
#: ``identifier``), has C++ language linkage wherever it is written.
_CLASS_BODY = "field_declaration_list"

#: A word of a definition's specifiers, a qualified name as one word.
_SPECIFIER_WORD = re.compile(r"[A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*")

#: An innermost bracket group of a specifier text: an attribute's arguments,
#: template arguments, a ``[[..]]`` attribute.
_SPECIFIER_GROUP = re.compile(r"\([^()]*\)|<[^<>]*>|\[[^\[\]]*\]")

#: Specifier words that name a type by themselves.
_BUILTIN_TYPE_WORDS: frozenset[str] = frozenset(
    "void char short int long float double signed unsigned bool _Bool auto wchar_t "
    "char8_t char16_t char32_t".split())

#: Specifier words that are neither a type name nor a storage class that
#: changes linkage.
_PLAIN_SPECIFIER_WORDS: frozenset[str] = frozenset(
    "const volatile restrict __restrict constexpr extern struct union enum class typename "
    "__extension__ __attribute__ __declspec alignas _Alignas _Noreturn noexcept "
    "__cdecl __stdcall __fastcall __vectorcall".split())


def c_family_in_unnamed_namespace(node: "tree_sitter.Node") -> bool:
    """Whether an unnamed namespace stands anywhere above ``node``: its
    members have internal linkage."""
    current = node.parent
    while current is not None:
        if current.type == "namespace_definition" and not any(
                child.type in _NAMESPACE_NAMES for child in current.children):
            return True
        current = current.parent
    return False


def _linkage_is_unreadable(definition: "tree_sitter.Node", source: bytes) -> bool:
    """Whether the specifiers of ``definition`` (its text before the
    declarator) hold ``inline``, or a word that is neither a keyword nor the
    return type's name.

    Such a word is a macro, and a macro is where a header hides ``static``:
    zstd writes ``MEM_STATIC unsigned ZSTD_isLegacy(..)``, where
    ``MEM_STATIC`` is ``static inline``. The grammar cannot expand it and
    reads it into the type (``MEM_STATIC unsigned`` as one sized type) or
    beside it with an error node, so the TEXT is read: with comments and
    bracket groups removed, a specifier list names its type with built-in
    words (``unsigned long``) or with exactly one other word (``size_t``,
    ``struct foo``, ``ns::T``). Anything more is a word whose expansion is not
    known, and so is the linkage.
    """
    declarator = definition.child_by_field_name("declarator")
    end = declarator.start_byte if declarator is not None else definition.end_byte
    text = without_comments(source[definition.start_byte:end].decode("utf-8", "replace"))
    while (stripped := _SPECIFIER_GROUP.sub(" ", text)) != text:
        text = stripped
    words = _SPECIFIER_WORD.findall(text)
    if any("inline" in word for word in words):
        return True
    type_names = [
        word for word in words
        if word not in _PLAIN_SPECIFIER_WORDS and word not in _BUILTIN_TYPE_WORDS
    ]
    return len(type_names) > (0 if any(word in _BUILTIN_TYPE_WORDS for word in words) else 1)


def c_family_has_c_linkage(
    definition: "tree_sitter.Node", source: bytes, *, default_c: bool = False,
) -> bool:
    """Whether the function ``definition`` defines has C language linkage and
    is visible outside its translation unit.

    True when the NEAREST linkage specification above it is ``extern "C"``,
    the block form (at any depth: inside a named namespace, or under the
    ``#ifdef __cplusplus`` guard) or the one-declaration prefix, or, with
    ``default_c`` (a C translation unit, where every function has C linkage),
    when no linkage specification is above it. False for:

    - a ``static`` function and one in an unnamed namespace (internal
      linkage, whatever the block says), and an ``inline`` one (no symbol is
      emitted for it unless it is used);
    - a definition whose specifiers hold a macro, which may expand to
      ``static`` (:func:`_linkage_is_unreadable`);
    - a function under a nearer ``extern "C++"``;
    - anything defined in a class body (a member, a constructor, and a
      ``friend`` too, which this does not tell apart), a member defined
      outside its class (a ``qualified_identifier``), an operator, a template.
    """
    name = c_family_declarator(definition).name
    if name is None or name.type != "identifier":
        return False
    if (
        c_family_is_static(definition, source)
        or c_family_in_unnamed_namespace(definition)
        or _linkage_is_unreadable(definition, source)
    ):
        return False
    c_linkage: Optional[bool] = None
    current = definition.parent
    while current is not None:
        if current.type in (_CLASS_BODY, "template_declaration"):
            return False
        if current.type == "linkage_specification" and c_linkage is None:
            value = current.child_by_field_name("value")
            c_linkage = value is not None and source[value.start_byte:value.end_byte] == b'"C"'
        current = current.parent
    return default_c if c_linkage is None else c_linkage


def c_family_parameter_list(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The ``parameter_list`` of a function definition or prototype, or None.

    The function's own declarator, at any depth (:func:`c_family_declarator`).
    A C++ conversion operator (``operator bool() const``) has none: its
    parameter list sits in the ``operator_cast``'s abstract declarator.
    """
    declarator = _own_function_declarator(node)
    if declarator is None:
        return None
    return next((c for c in declarator.children if c.type == "parameter_list"), None)


#: The literal nodes ``c_family_is_macro_argument_list`` looks for.
_LITERALS = frozenset({
    "number_literal", "string_literal", "char_literal", "raw_string_literal",
    "concatenated_string",
})


def c_family_is_macro_argument_list(param_list: Optional["tree_sitter.Node"]) -> bool:
    """Whether a ``parameter_list`` is a macro call's ARGUMENT list: one in
    which parse recovery left a literal where a parameter must be (an
    ``ERROR`` child holding a number, string or character literal).

    No parameter is a literal, so such a list names no function (WI-tikop's
    rule): zstd's ``ZSTD_BT_GET_ALL_MATCHES_FN(dictMode, 3)`` in a macro
    body, which tree-sitter-c reads as a prototype (WI-virir form 3), and
    pytorch's ``SMALL_INDEX(scalar_t, index_t, unsigned int, 2, 2, -2);``
    in a function body, which tree-sitter-cuda reads as a definition whose
    "signature" is the rest of the body (WI-nokuh). An ``ERROR`` holding no
    literal (``void* XXH_RESTRICT acc``, an unknown qualifier macro) is a
    parameter the grammar could not read, and says nothing either way.
    """
    if param_list is None:
        return False
    return any(
        child.type == "ERROR"
        and any(n.type in _LITERALS for n in iter_tree(child))
        for child in param_list.children
    )


#: The nodes a member function's declarator holds after its parameter list
#: that make it another function: cv-qualifiers and a ref-qualifier.
_FUNCTION_QUALIFIERS = frozenset({"type_qualifier", "ref_qualifier"})


def c_family_function_qualifiers(node: "tree_sitter.Node", source: bytes) -> tuple[str, ...]:
    """A C++ member function's cv-qualifiers and ref-qualifier, sorted
    (WI-pohom-turot part 1): ``const``, ``volatile``, ``&``, ``&&``; ``()``
    for a function with none, or for a node that declares no function.

    ``T& data()`` and ``const T& data() const``, ``r() &`` and ``r() &&``
    are different functions with one parameter list: these words are what
    tell them apart, so they are identity input (the decorators slot, and
    :func:`c_family_callable_label`). They are read off the function's own
    declarator, so an in-class definition, an out-of-class one and a pure
    virtual declaration read the same. A trailing return type
    (``h() const -> int``), ``noexcept``, ``override``, ``final`` and
    ``= 0`` are other nodes and stay out. Sorted, not interpreted:
    ``const volatile`` and ``volatile const`` are one spelling.
    """
    declarator = _own_function_declarator(node)
    if declarator is None:
        return ()
    return tuple(sorted(
        _text(source, c.start_byte, c.end_byte)
        for c in declarator.children if c.type in _FUNCTION_QUALIFIERS
    ))


def _parameter_name_node(param: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The identifier one parameter declares (``*&x`` -> ``x``), None if unnamed."""
    current = param.child_by_field_name("declarator")
    while current is not None and current.type not in ("identifier", "field_identifier"):
        inner = current.child_by_field_name("declarator")
        if inner is None:
            inner = next(
                (c for c in current.named_children
                 if c.type.endswith("declarator") or c.type == "identifier"),
                None,
            )
        current = inner
    return current


def c_family_parameter_name(param: "tree_sitter.Node", source: bytes) -> str:
    """The declared name of one parameter (``*&x`` -> ``x``), "" if unnamed."""
    current = _parameter_name_node(param)
    if current is None:
        return ""
    return source[current.start_byte:current.end_byte].decode("utf-8", errors="replace")


#: The parameter nodes of a C-family ``parameter_list``.
_PARAMETER_TYPES = frozenset({
    "parameter_declaration", "optional_parameter_declaration",
    "variadic_parameter_declaration",
})


def c_family_parameter_declarator(param: "tree_sitter.Node", source: bytes) -> str:
    """One parameter's declarator marks as written, its name removed
    (WI-pohom-turot): ``int* const p`` -> ``*const``, ``int a[3]`` -> ``[3]``,
    ``int (*cb)(int x)`` -> ``(*)(int)``, ``Args&&... a`` -> ``&&...``; ""
    for a plain name or none.

    The pointer, reference, array and function shapes, and a qualifier
    written inside them, are what tell ``f(int)`` from ``f(int*)``; the type
    before the declarator does not hold them. The name is not an identity
    input, so it is cut out -- and so are the names of a function pointer's
    own parameters -- which makes a prototype's unnamed ``int (*)(int)`` the
    definition's ``int (*cb)(int x)``. Nothing is evaluated: ``a[]`` is not
    ``*a``. The rest is written in :func:`layout_free`'s canonical spacing,
    comments dropped.
    """
    declarator = param.child_by_field_name("declarator")
    if declarator is None:
        return ""
    names = [_parameter_name_node(param)]
    names.extend(
        _parameter_name_node(n) for n in iter_tree(declarator) if n.type in _PARAMETER_TYPES
    )
    pieces: list[str] = []
    start = declarator.start_byte
    for name in sorted((n for n in names if n is not None), key=lambda n: n.start_byte):
        pieces.append(_text(source, start, name.start_byte))
        start = name.end_byte
    pieces.append(_text(source, start, declarator.end_byte))
    return layout_free(" ".join(pieces))


def c_family_parameters(
    param_list: "tree_sitter.Node", source: bytes,
) -> list[dict[str, Any]]:
    """``meta["parameters"]`` for a C-family parameter list (WI-hilum, ADR-0058).

    ``f(void)`` declares no parameter. ``int y = 2`` is an
    ``optional_parameter_declaration`` (``default``); C's ``...`` token and a
    pack ``Args&&... args`` (``variadic_parameter_declaration``) take any number
    of arguments (``variadic``). The type is the text before the declarator,
    qualifiers included (``const char``, GLSL ``in vec2``, HLSL ``uniform
    float``): what the readers that take it as a type NAME (taint contracts,
    framework ``parameter_type`` patterns, ``cpp.py``'s ``#if``-alternative
    check) compare. The ``*`` / ``&`` / ``[2]`` belong to the declarator and
    are not in it; they are written beside it as ``declarator``
    (:func:`c_family_parameter_declarator`, WI-pohom-turot), which the stable
    id hashes with the type (``overload_arity.declared_arity_of_entries``). A
    default written only on a separate C++ declaration is merged in by
    ``cpp.py`` at registration, never here.
    """
    entries: list[dict[str, Any]] = []
    for child in param_list.children:
        if child.type == "...":
            entries.append(parameter_entry("...", variadic=True))
            continue
        if child.type not in _PARAMETER_TYPES:
            continue
        declarator = child.child_by_field_name("declarator")
        end = declarator.start_byte if declarator is not None else (
            child.child_by_field_name("type") or child
        ).end_byte
        type_text = " ".join(
            source[child.start_byte:end].decode("utf-8", errors="replace").split()
        ) or None
        if child.type == "parameter_declaration" and declarator is None and type_text == "void":
            continue  # ``f(void)``: the C spelling of an empty list (``f(void*)`` is not)
        entries.append(parameter_entry(
            c_family_parameter_name(child, source), type_text,
            default=child.type == "optional_parameter_declaration",
            variadic=child.type == "variadic_parameter_declaration",
            declarator=c_family_parameter_declarator(child, source),
        ))
    return entries


def c_family_reparse(
    parser: "tree_sitter.Parser", tree: "tree_sitter.Tree", source: bytes, respelled: bytes,
) -> "tree_sitter.Tree":
    """The parse of ``respelled`` when it has strictly less damage than
    ``tree`` (the parse of ``source``), else ``tree``.

    For an analyzer that reparses a file with constructs its grammar cannot
    read spelled away, byte for byte (C++ class macros, WI-divus;
    Objective-C members under ``#ifdef``, WI-rivin): the spans of the
    respelled parse are the file's, and a respelling that repairs nothing
    is not kept. Damage is ERROR and MISSING nodes: a member read as C under
    ``#ifdef`` is damaged by a MISSING ``;`` alone."""
    if respelled == source:
        return tree
    retry = parser.parse(respelled)
    return retry if c_family_parse_damage(retry) < c_family_parse_damage(tree) else tree


def c_family_parse_damage(tree: "tree_sitter.Tree") -> int:
    """How many ERROR and MISSING nodes ``tree`` holds: the measure
    :func:`c_family_reparse` compares two parses of one file by.

    Only the nodes above damage are entered (``has_error``), so a large file
    with one error costs little. A child is counted before that is asked of
    it: an ERROR inside an ERROR can have no error of its own."""
    root = tree.root_node
    if not root.has_error:
        return 0
    count, pending = int(root.type == "ERROR"), [root]
    while pending:
        for child in pending.pop().children:
            count += child.type == "ERROR" or child.is_missing
            if child.has_error:
                pending.append(child)
    return count


#: The C-family nodes that scope a definition, and the child naming each. A
#: class-template specialisation (``template <> struct Tr<int>``) is named by
#: its ``template_type``, arguments kept, so the members of ``Tr<int>`` and
#: ``Tr<float>`` do not tie (WI-rosog).
_SCOPE_NAMES = {
    "namespace_definition": (
        "namespace_identifier", "nested_namespace_specifier", "identifier",
    ),
    "class_specifier": ("type_identifier", "template_type"),
    "struct_specifier": ("type_identifier", "template_type"),
    "union_specifier": ("type_identifier", "template_type"),
}


def c_family_scope_chain(
    node: "tree_sitter.Node", source: bytes, *, types: bool = True, functions: bool = False,
    guards: bool = False, signatures: bool = False,
) -> list[str]:
    """The names of the scopes enclosing ``node``, outermost first.

    By default the namespaces and classes: an inline member function is named
    by its bare ``field_identifier`` (``int size() { ... }`` in ``struct A``), so
    two classes' ``size`` share a name; the chain is what tells them apart in a
    stable_id's qualified name. ``functions=True`` adds the enclosing function
    definitions, by the name their declarator declares, for a producer that
    emits declarations at block scope (an HLSL local, a C ``struct`` declared
    inside a function; INV-punig). ``types=False`` leaves the namespaces and
    classes out: C scopes a tag declared inside a ``struct`` to the file
    (C11 6.2.1), so its chain is the functions alone. An anonymous namespace
    or class, or a macro-named function, contributes nothing. ``guards=True``
    adds the preprocessor branches open at ``node``
    (:func:`c_family_open_guards`), each at the level it opens in.
    ``signatures=True`` (with ``functions``) labels an enclosing function by
    :func:`c_family_callable_label` instead of its bare name, and a lambda
    bound to a variable by that variable, for a language with overloads.
    """
    chain: list[str] = []
    starts: list[int] = []
    child, current = node, node.parent
    while current is not None:
        name_types = _SCOPE_NAMES.get(current.type) if types else None
        if name_types is not None:
            name = next((c for c in current.children if c.type in name_types), None)
            if name is not None:
                chain.append(
                    source[name.start_byte:name.end_byte].decode("utf-8", errors="replace")
                )
                starts.append(current.start_byte)
        elif functions and signatures and current.type in _CALLABLE_SCOPES:
            label = c_family_callable_label(current, child, source)
            if label is not None:
                chain.append(label)
                starts.append(current.start_byte)
        elif functions and current.type == "function_definition":
            declared = c_family_declarator(current).name
            if declared is not None:
                chain.append(
                    source[declared.start_byte:declared.end_byte].decode(
                        "utf-8", errors="replace",
                    )
                )
                starts.append(current.start_byte)
        child, current = current, current.parent
    if guards:
        return c_family_with_guards(node, source, list(zip(starts, chain, strict=True)))
    chain.reverse()
    return chain


#: The nodes :func:`c_family_callable_label` labels.
_CALLABLE_SCOPES = frozenset({"function_definition", "lambda_expression"})


def c_family_callable_label(
    node: "tree_sitter.Node", child: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """A callable's label in the scope chain of ``child``, one of its
    children, for a language with overloads (C++, HLSL; WI-finam, the defect
    WI-podor fixed for Swift); ``None`` unless ``child`` is the callable's
    body. Only what the body declares is local to it, and only a definition
    whose declarator holds a parameter list is a function: tree-sitter reads
    ``class C MACRO : public B { .. }`` as a function definition of
    ``thread_ctx_t``-like name with no parameter list whose TYPE is ``class
    C``; neither that class nor its members are locals of a function.

    A function definition is labelled by its name and the parameter types its
    own stable id hashes (``declared_arity_of_entries`` over
    :func:`c_family_parameters`, the typed tier's ``(T1,T2)``): ``h(int)``,
    ``operator==(int)``, ``A(double)``, followed by its cv- and
    ref-qualifiers (:func:`c_family_function_qualifiers`: ``d const``,
    ``r(int) &&``; WI-pohom-turot). A name alone is shared by two
    overloads, two constructors, two operator overloads, a member and its
    ``const`` twin, and the declarations local to them tied. A function
    whose parameters declare no type and that has no qualifier (``f()``,
    ``f(void)``) keeps its bare name. A lambda bound to a variable is labelled
    by it (``a = []``: two lambdas' locals tied); an unbound lambda (a call
    argument) and a macro-named function have no label. Neither label can
    meet the other or a type's name: a name holds no ``(`` or space.
    """
    if node.child_by_field_name("body") != child:
        return None
    if node.type == "lambda_expression":
        binding = node.parent
        target = binding.child_by_field_name("declarator") if binding is not None else None
        if binding is None or binding.type != "init_declarator" or target is None:
            return None
        return f"{_text(source, target.start_byte, target.end_byte)} = []"
    shape = c_family_declarator(node)
    if shape.name is None or shape.function_declarator is None:
        return None  # a misparse (``class C MACRO : B {``) declares no function
    name = _text(source, shape.name.start_byte, shape.name.end_byte)
    params = c_family_parameter_list(node)
    arity = declared_arity_of_entries(c_family_parameters(params, source)) if params else None
    qualifiers = "".join(f" {q}" for q in c_family_function_qualifiers(node, source))
    return name + (arity.type_signature if arity is not None else "") + qualifiers


def c_family_with_guards(
    node: "tree_sitter.Node", source: bytes, scopes: list[tuple[int, str]],
) -> list[str]:
    """The labels of ``scopes`` (each an enclosing scope's first byte and its
    label, innermost first, as a walk up the parents collects them) and of the
    preprocessor branches open at ``node`` (:func:`c_family_open_guards`),
    outermost first: each branch sits at the level it opens in, so ``#ifdef
    A`` around ``namespace n`` comes before ``n`` and ``#ifdef A`` inside it
    after. Labels of one scope (``A``, ``B`` of ``class A::B``) keep their
    order."""
    merged = sorted([*reversed(scopes), *c_family_open_guards(node, source)], key=lambda e: e[0])
    return [label for _start, label in merged]


#: The directive tokens of a preprocessor conditional (tree-sitter-c, and the
#: grammars that extend it), by what each does to the open branches.
_GUARD_OPENS = frozenset({"#if", "#ifdef", "#ifndef"})
_GUARD_BRANCHES = frozenset({"#elif", "#elifdef", "#elifndef", "#else"})
#: The opening of an include guard: ``#ifndef X`` or ``#if !defined(X)``.
_INCLUDE_GUARD = re.compile(r"#ifndef (\w+)|#if !defined ?\(?(\w+)\)?")
#: A ``#pragma once`` line, which may precede an include guard (both idioms
#: in one header): it chooses nothing either.
_PRAGMA_ONCE = re.compile(r"^[ \t]*#[ \t]*pragma[ \t]+once[ \t]*$", re.MULTILINE)
#: A backslash line continuation: layout inside a directive.
_CONTINUATION = re.compile(r"\\\r?\n")


class _GuardEvent(NamedTuple):
    """One directive of a file's conditionals, in source order: an ``open``
    (``#if`` / ``#ifdef`` / ``#ifndef``), a ``branch`` (``#elif`` /
    ``#elifdef`` / ``#else``) or a ``close`` (``#endif``); its label; and the
    byte where its line ends (an include guard's ``#define`` follows it)."""

    start: int
    op: str
    label: str
    line_end: int


def _directive_line_end(source: bytes, start: int) -> int:
    """Where the directive line holding byte ``start`` ends: its first line
    break that no backslash continues."""
    while True:
        newline = source.find(b"\n", start)
        if newline < 0:
            return len(source)
        before = newline - 1 if source[newline - 1:newline] == b"\r" else newline
        if source[before - 1:before] != b"\\":
            return newline
        start = newline + 1


def _guard_events(root: "tree_sitter.Node", source: bytes) -> list[_GuardEvent]:
    """Every conditional directive of the tree, in source order, each labelled
    as written in canonical spacing: its keyword, then the rest of its line
    (``#ifdef X``, ``#if defined(A)&&defined(B)``; ``layout_free``, comments and
    a backslash line continuation being layout too); ``#else`` alone.

    Read off the directive TOKENS, not the tree's nesting: when a branch's
    ``#endif`` falls inside a block it did not open -- ``#ifdef __cplusplus
    extern "C" { #endif``, in most C headers -- tree-sitter's recovery keeps
    the rest of the file inside the conditional and reads that ``#endif`` as a
    stray ``preproc_call``; a directive inside an argument or parameter list
    is a bare token of an ``ERROR`` node. In source order each branch opens
    and closes where the preprocessor opens and closes it.
    """
    events: list[_GuardEvent] = []
    for node in iter_tree(root):
        if node.type == "pp":  # a Pascal directive token (WI-zisam), in no C grammar
            pascal = _pascal_guard_event(node, source)
            if pascal is not None:
                events.append(pascal)
            continue
        if node.type == "preproc_directive":  # a stray ``#endif``, ``#else``, ``#elif``
            keyword = "".join(_text(source, node.start_byte, node.end_byte).split())
        elif node.child_count == 0 and not node.is_missing:
            keyword = node.type
        else:
            continue
        if keyword not in _GUARD_OPENS and keyword not in _GUARD_BRANCHES and keyword != "#endif":
            continue
        line_end = _directive_line_end(source, node.end_byte)
        if keyword in _GUARD_OPENS or keyword in ("#elif", "#elifdef", "#elifndef"):
            operand = _CONTINUATION.sub(" ", _text(source, node.end_byte, line_end))
            label = f"{keyword} {layout_free(operand)}".rstrip()
        else:
            label = keyword
        op = "open" if keyword in _GUARD_OPENS else "close" if keyword == "#endif" else "branch"
        events.append(_GuardEvent(node.start_byte, op, label, line_end))
    events.sort()
    return _without_include_guard(root, source, events)


#: Pascal's conditional directives, by what each does to the open branches
#: (WI-zisam, decision C2): tree-sitter-pascal reads ``{$IFDEF X}`` as one
#: ``pp`` token, in source order like C's directive tokens.
_PASCAL_GUARD_OPS = {
    "IF": "open", "IFDEF": "open", "IFNDEF": "open", "IFOPT": "open",
    "ELSE": "branch", "ELSEIF": "branch", "ENDIF": "close", "IFEND": "close",
}
_PASCAL_DIRECTIVE = re.compile(r"\{\$\s*(\w+)")


def _pascal_guard_event(node: "tree_sitter.Node", source: bytes) -> Optional[_GuardEvent]:
    """A Pascal ``pp`` token as a :class:`_GuardEvent` (``{$IFDEF X}``
    opens, ``{$ELSE}`` / ``{$ELSEIF ...}`` branch, ``{$ENDIF}`` / ``{$IFEND}``
    close), labelled by the whole directive, its text between ``{$`` and
    ``}`` in canonical spacing, as written (``{$IFDEF FAST}``; the keyword's
    case is kept); None for any
    other directive (``{$mode objfpc}``, ``{$I file}``). Read for Pascal's
    routines (``pascal.py``) through :func:`c_family_open_guards`, so its
    branches are named as C's are. The ``(*$IFDEF X*)`` spelling is a comment
    to the grammar and is not read."""
    text = _text(source, node.start_byte, node.end_byte)
    match = _PASCAL_DIRECTIVE.match(text)
    op = _PASCAL_GUARD_OPS.get(match.group(1).upper()) if match is not None else None
    if op is None:
        return None
    inner = text[2:].removesuffix("}")
    return _GuardEvent(node.start_byte, op, f"{{${layout_free(inner)}}}", node.end_byte)


def _without_include_guard(
    root: "tree_sitter.Node", source: bytes, events: list[_GuardEvent],
) -> list[_GuardEvent]:
    """``events`` without the file's include guard, when it has one.

    An include guard -- ``#ifndef FOO_H`` / ``#define FOO_H`` / ... /
    ``#endif`` around a whole file, or ``#if !defined(FOO_H)`` -- keeps a
    header from being read twice; it chooses between no alternatives, and its
    macro's name is a spelling of the file's path. Hashed, it would move every
    id of a header whose guard is renamed. It is recognised when the file's
    first directive opens it, nothing but comments and ``#pragma once``
    precedes it (a header often has both idioms), the next
    lines ``#define`` its macro, it has no ``#elif`` / ``#else``, and its
    ``#endif`` is the file's last directive with nothing but comments after
    it (the rest of that directive's line included: ``#endif FOO_H``).
    """
    if not events or events[0].op != "open":
        return events
    match = _INCLUDE_GUARD.fullmatch(events[0].label)
    if match is None or _PRAGMA_ONCE.sub("", without_comments(_text(source, 0, events[0].start))).strip():
        return events
    macro = match.group(1) or match.group(2)
    define = min(
        (n for n in iter_tree(root) if n.type == "preproc_def" and n.start_byte > events[0].start),
        key=lambda n: n.start_byte, default=None,
    )
    if define is None or without_comments(
        _text(source, events[0].line_end, define.start_byte)
    ).strip():
        return events
    name = define.child_by_field_name("name")
    if name is None or _text(source, name.start_byte, name.end_byte) != macro:
        return events
    depth = 0
    for index, event in enumerate(events):
        depth += {"open": 1, "close": -1}.get(event.op, 0)
        if event.op == "branch" and depth == 1:
            return events
        if depth == 0:
            tail = without_comments(_text(source, event.line_end, len(source)))
            if index != len(events) - 1 or tail.strip():
                return events
            return events[1:index]
    return events


def _text(source: bytes, start: int, end: int) -> str:
    return source[start:end].decode("utf-8", errors="replace")


#: The last file's guard events, by the identity of its source and its root,
#: ONE PER THREAD (attribute ``entry``). The C, C++, CUDA and Objective-C
#: analyzers run at once, each on its own thread of ``run_all_analyzers``'
#: pool, and all of them read this: a single module-wide slot let one thread
#: replace it between another's check and its read, so that thread labelled
#: its declaration with ANOTHER file's branches -- a stable id that changed
#: with the machine's load (zstd ``xxhash.h`` ``XXH64_update`` hashed no
#: branch in one of eight runs).
_GUARD_CACHE = threading.local()


def c_family_open_guards(node: "tree_sitter.Node", source: bytes) -> list[tuple[int, str]]:
    """The preprocessor branches open at ``node``, outermost first, each as
    its opening directive's first byte and its label (WI-sifar).

    A branch is named as a Swift ``#if`` branch is (``swift._swift_branches``):
    by its conditional's opening directive and, after the first, its own:
    ``#ifdef A``, ``#if B #elif C``, ``#ifndef D #else``, each as written (not
    evaluated: ``#ifdef X`` is not ``#if defined(X)``, and the operands of
    ``||`` / ``&&`` keep their order). A file's include guard is left out
    (:func:`_without_include_guard`); ``#if 0`` is a branch like any other.
    """
    root = node
    while root.parent is not None:
        root = root.parent
    kept_work.used(c_family_open_guards, id(source))
    cached: Optional[tuple[bytes, int, list[_GuardEvent]]] = getattr(_GUARD_CACHE, "entry", None)
    if cached is None or cached[0] is not source or cached[1] != root.id:
        with kept_work.filling(c_family_open_guards, id(source)):
            cached = (source, root.id, _guard_events(root, source))
            _GUARD_CACHE.entry = cached
    stack: list[tuple[int, str, str]] = []  # (opening byte, the "#if X" head, the branch)
    for event in cached[2]:
        if event.start >= node.start_byte:
            break
        if event.op == "open":
            stack.append((event.start, event.label, event.label))
        elif not stack:
            continue
        elif event.op == "branch":
            start, head, _branch = stack[-1]
            stack[-1] = (start, head, f"{head} {event.label}")
        else:
            stack.pop()
    return [(start, branch) for start, _head, branch in stack]
