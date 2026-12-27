# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which class-template specialization a C++ call reaches, read from the source.

THE QUESTION. ``ParamTraits<nsresult>::Read(reader, p)`` is a member of the
specialization that the argument ``nsresult`` selects, and ``ReadParam(reader,
&rv)`` reaches the same member through a free function template whose body is
``ParamTraits<P>::Read(reader, p)``. The template's bare name does not say
which: a traits template has a specialization per type, each with a ``Read``.
The C++ analyzer (``cpp.py``) reads the declarations into one
``CppReceivers``, the subclass of ``CppTemplates`` in ``cpp_receivers``, in its
first pass, over every file, and asks it in the second.

HOW AN ANSWER IS MADE, in the language's own order:

1. The argument's type. Written (``ParamTraits<nsID>``, ``ReadParam<nsID>``),
   or the DECLARED type of the argument expression: a local of an enclosing
   block, a parameter, a data member of a class whose definition is in the
   tree, through ``&``, ``*``, ``.``, ``->``, a cast, ``std::move``
   (``type_of``). A type name is looked up from the place it is written: the
   enclosing scopes from the innermost out, then the file's using-directives
   and using-declarations; a ``typedef`` or ``using X = ..`` is replaced by
   what it names (``_canonical``).
2. A function template's parameters are deduced from those types
   (``_deduce``), and each ``Trait<..P..>::m`` in its body is read with them
   (``forwarded``).
3. The specialization: every pattern is matched against the arguments
   (``_unify``); an explicit specialization wins, else the one most
   specialized partial, else the primary template (``_instantiate``).
4. The member: the specialization's own, or the one its bases give, each base
   read with the arguments it is written with (``_declaring``). That is the
   chain ``ParamTraits<P> : ParamTraitsMozilla<P> : ..``, at whose end a type
   has its specialization.

A WRONG ANSWER IS WORSE THAN NONE, so a type can be ``OPAQUE`` and a match
``UNKNOWN`` (``_Match``): ``auto``, a template parameter of the enclosing
template, an array, two declarations of one name that disagree, a constraint
(``requires``, a concept), an alias template. One that could change the
answer leaves the call unresolved.

TWO NAMES CAN BE ONE TYPE, and where the typedef is in no file of the tree the
source does not say so (``_apart``). ``int`` may be the ``int32_t`` that has a
specialization of its own one level above ``int``'s: unresolved. Two names
nothing declares (``nsresult`` and ``HANDLE``) may be one type too, but every
name of a system header would then rule out every other; so for a type whose
specializations include such a name, and for such a type, only a
specialization that names the type, or its template, is an answer, never the
primary template by default (``_declaring``).

NOTHING HERE RUNS AWAY. C++'s own template instantiation can: ``template
<class T> struct B : B<T*>, B<T**> {}`` has no end, and a type can double at
each step. Every walk is therefore bounded, whatever the source says: text is
read to ``_DEPTH`` levels of ``<``, an alias is read once and one that leads
to itself is ``OPAQUE``, a type past ``_PARTS`` parts is ``OPAQUE``, a
question visits each base class once and ``_VISITS`` at most, the name of a
base is looked up through ``_OUTWARD`` classes around it, an expression is
followed ``_DEPTH`` deep.

WHAT IS NOT READ. A specialization that a macro writes
(``DEFINE_IPC_SERIALIZER_WITH_FIELDS(T, ..)``) is not in the syntax tree: its
type gets no answer here unless the primary template has the member itself.
The declared type of a function call's result is not read here (``CppReceivers``
reads it); a conversion, ``T::Inner`` of a template instance, and a
using-directive of an included header are not read at all.
Nor is a class no file of the tree defines: a typedef it declares, or a member
function that hides the free one, is not seen from a class derived from it.
A specialization for such a typedef of a template's instance (``Tr<IntList>``
where a header elsewhere says ``typedef List<int> IntList;``) is not seen to
be the one for ``List<int>``, which then goes to ``Tr<List<T>>``.

WHAT IT COSTS. A traits template has thousands of specializations and a
generated function thousands of calls, so nothing is done per pair of them:
a type is matched once (``_instantiate``), against the patterns whose outer
name it has or may stand for (``_Patterns``), and what a block of a function
declares is read once (``_read_block``).
"""
from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, field
from enum import IntEnum
from typing import TYPE_CHECKING, Callable, Generic, Iterator, NamedTuple, Optional, TypeVar

from hypergumbo_core.analyze.base import iter_tree, node_text
from hypergumbo_core.analyze.c_family import (
    CFamilyAncestors, c_family_around, c_family_in_unnamed_namespace, c_family_is_static, c_family_root,
)
from hypergumbo_core.member_names import mask_type_arguments, split_outside_arguments

if TYPE_CHECKING:
    import tree_sitter


class CppType(NamedTuple):
    """A type as a tree: ``const mozilla::Maybe<T>&`` is ``name``
    ``mozilla::Maybe``, ``args`` ``(T,)``, ``marks`` ``&``, ``const``. For a
    pointer ``const`` is the pointee's. A template parameter is ``$T``."""

    name: str
    args: Optional[tuple["CppType", ...]] = None
    marks: str = ""
    const: bool = False


#: A type that is not known: it matches nothing and rules nothing out.
OPAQUE = CppType("?")
#: An array type: known not to be any type an argument is given here.
_ARRAY = CppType("[]")

_TOKEN = re.compile(r"\s*(::|&&|\.\.\.|[A-Za-z_]\w*|\d[\w']*|->|\S)")
#: The words a fundamental type is spelled with, and each spelling's one name.
_FUNDAMENTAL_WORDS = frozenset({
    "unsigned", "signed", "long", "short", "int", "char", "double", "float", "bool",
    "void", "wchar_t", "char8_t", "char16_t", "char32_t",
})
#: The other words for a value a template argument can be.
_LITERALS = frozenset({"true", "false", "nullptr"})
#: The fundamental types each standard integer name is, on one platform or
#: another: which of them is not in the source.
_SIGNED, _UNSIGNED = frozenset({"int", "long", "long long"}), frozenset({
    "unsigned int", "unsigned long", "unsigned long long"})
_INTEGER_NAMES: dict[str, frozenset[str]] = {
    "int8_t": frozenset({"signed char", "char"}), "uint8_t": frozenset({"unsigned char", "char"}),
    "int16_t": frozenset({"short", "int"}), "uint16_t": frozenset({"unsigned short", "unsigned int"}),
    "int32_t": frozenset({"int", "long"}), "uint32_t": frozenset({"unsigned int", "unsigned long"}),
    "int64_t": frozenset({"long", "long long"}),
    "uint64_t": frozenset({"unsigned long", "unsigned long long"}),
    "size_t": _UNSIGNED, "uintptr_t": _UNSIGNED, "uintmax_t": _UNSIGNED,
    "ptrdiff_t": _SIGNED, "intptr_t": _SIGNED, "intmax_t": _SIGNED, "ssize_t": _SIGNED,
}
_IGNORED_WORDS = frozenset({"typename", "struct", "class", "enum", "union", "volatile"})
#: Standard alias templates that only strip a type's qualifiers: what is
#: left of the argument. (``std::remove_cvref_t<P>`` is how a forwarding
#: function template names the type it was given.)
_QUALIFIER_STRIPPERS: dict[str, tuple[bool, bool]] = {
    # name: (drops a reference, drops const)
    "std::remove_cvref_t": (True, True),
    "std::decay_t": (True, True),
    "std::remove_reference_t": (True, False),
    "std::remove_cv_t": (False, True),
    "std::remove_const_t": (False, True),
}
_CASTS = frozenset({"static_cast", "reinterpret_cast", "const_cast", "dynamic_cast"})
_BLOCKS = frozenset({
    "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef",
})
_CLASSES = frozenset({"class_specifier", "struct_specifier", "union_specifier"})
#: Type specifiers written with their keyword: ``struct X``, ``enum X``.
_ELABORATED = _CLASSES | {"enum_specifier"}
#: Where a type's name is declared by a bodiless ``class X;``.
_DECLARING_PARENTS = _BLOCKS | {
    "translation_unit", "declaration_list", "field_declaration_list", "template_declaration",
}
#: A file other files include: what it declares is theirs too.
HEADERS = (".h", ".hpp", ".hxx", ".hh")
#: The node types ``CppTemplates.read`` reads.
READ_NODES = _CLASSES | {
    "enum_specifier", "alias_declaration", "type_definition", "function_definition",
    "declaration", "using_declaration", "preproc_include",
}
#: How deep an alias, a nested argument or an expression is followed; how
#: many types one type may be built of; how many base classes one question
#: visits. Past any of them the answer is "not known" (module docstring,
#: NOTHING HERE RUNS AWAY).
_DEPTH = 24
_PARTS = 256
_VISITS = 256
#: Through how many classes the name of a base is followed, when to read it
#: takes the bases of another class.
_OUTWARD = 4


def _fundamental(words: list[str]) -> str:
    """One name per fundamental type: ``long unsigned`` is ``unsigned long``,
    ``signed`` and ``signed int`` are ``int``."""
    unsigned = "unsigned" in words
    rest = [w for w in words if w not in ("unsigned", "signed")]
    if "char" in rest:
        return " ".join(w for w in words if w in ("unsigned", "signed", "char"))
    if "long" in rest or "short" in rest:
        rest = [w for w in rest if w != "int"]
    return ("unsigned " if unsigned else "") + " ".join(sorted(rest, key="long".__ne__) or ["int"])


def _number(text: str) -> str:
    """An integer literal as its value: ``0x10``, ``16u`` and ``1'6`` are
    ``16``; empty for one this does not read."""
    digits = text.replace("'", "").rstrip("uUlLzZ")
    try:
        return str(int(digits, 8 if re.fullmatch("0[0-7]+", digits) else 0))
    except ValueError:
        return ""


def _is_integer(name: str) -> bool:
    """Whether ``name`` is an integer type's own, ``bool`` apart: what a
    ``typedef`` most often renames."""
    return name.split(" ", 1)[0] in _FUNDAMENTAL_WORDS and name not in (
        "bool", "void", "float", "double", "long double")


def _is_result(of: "CppType") -> bool:
    """Whether ``of`` is what a standard alias or variable template gives
    (``std::enable_if_t<..>``, ``std::is_enum_v<T>``): any type or value."""
    return of.args is not None and of.name.startswith("std::") and of.name.endswith(("_t", "_v"))


def _is_literal(name: str) -> bool:
    return name[0].isdigit() or name in _LITERALS


class _TypeReader:
    """``parse_type`` over the tokens of one type's text."""

    def __init__(self, text: str) -> None:
        self.tokens = _TOKEN.findall(text)
        self.at = 0
        self.nested = 0

    def peek(self) -> str:
        return self.tokens[self.at] if self.at < len(self.tokens) else ""

    def take(self) -> str:
        token = self.peek()
        self.at += 1
        return token

    def arguments(self) -> tuple[CppType, ...]:
        """The arguments after a ``<``, up to and over its ``>``. One that is
        not a type or a plain value is ``OPAQUE``."""
        found: list[CppType] = []
        self.nested += 1
        while self.peek() and self.peek() != ">":
            # Past the depth the argument's tokens are skipped as one.
            read = self.type() if self.nested <= _DEPTH else OPAQUE
            depth = 0
            while self.peek() and (depth or self.peek() not in (",", ">")):
                if self.peek() == "[" and not depth and read is not OPAQUE:
                    read = _ARRAY
                elif read is not _ARRAY:
                    read = OPAQUE
                token = self.take()
                depth += (token in "(<[{") - (token in ")>]}")
            found.append(read)
            if self.peek() == ",":
                self.take()
        self.take()
        self.nested -= 1
        return tuple(found)

    def type(self) -> CppType:
        const = False
        words: list[str] = []
        name, args = "", None
        while token := self.peek():
            if token == "const":
                const = True
            elif token in _FUNDAMENTAL_WORDS and not name:
                words.append(token)
            elif token not in _IGNORED_WORDS:
                break
            self.take()
        if words:
            name = _fundamental(words)
        else:
            if self.peek() == "::":
                name = self.take()
            while re.match(r"\w", self.peek()):
                name += self.take()
                if self.peek() == "<":
                    self.take()
                    args = self.arguments()
                    break
                if self.peek() != "::":
                    break
                name += self.take()
        if name[:1].isdigit():
            name = _number(name)
        if not name or name in ("auto", "::") or self.peek() == "::":
            return OPAQUE  # ``auto``, an expression, ``Tp<T>::Inner``
        marks = ""
        while self.peek() in ("const", "volatile", "*", "&", "&&", "..."):
            token = self.take()
            if token == "const":
                const = const or not marks
            elif token != "volatile":
                marks += token
        return CppType(name, args, marks, const)


def parse_type(text: str) -> CppType:
    """The type ``text`` writes; ``OPAQUE`` for one this does not read (a
    function type, ``decltype(..)``, ``Tp<T>::Inner``)."""
    reader = _TypeReader(text)
    read = reader.type()
    if reader.peek() == "[" and read is not OPAQUE:
        return _ARRAY
    return OPAQUE if reader.peek() else read


def _pointing(base: CppType, marks: str, const: bool) -> CppType:
    """``base`` with ``marks`` written after it and ``const`` before: what
    ``const T*`` is for a ``T`` that is itself ``base``."""
    if base in (OPAQUE, _ARRAY):
        return OPAQUE
    if not marks:
        return base._replace(const=base.const or (const and not base.marks))
    held = base.marks.rstrip("&")
    reference = base.marks[len(held):]
    if reference:
        if "*" in marks:
            return OPAQUE  # there is no pointer to a reference
        marks = "&&" if reference == marks == "&&" else "&"
    return base._replace(marks=held + marks, const=base.const or (const and not base.marks))


def _bounded(of: CppType) -> CppType:
    """``of``, or ``OPAQUE`` where it has grown past ``_PARTS`` types, marks
    or ``_DEPTH`` levels of arguments: ``template <class T> struct B : B<P<T,
    T>> {}`` doubles its argument at each step."""
    level, parts, depth = [of], 0, 0
    while level:
        parts += sum(1 + len(t.marks) for t in level)
        depth += 1
        if parts > _PARTS or depth > _DEPTH + 1:
            return OPAQUE
        level = [a for t in level for a in t.args or ()]
    return of


def _mentions(of: CppType, variables: tuple["_Variable", ...]) -> bool:
    """Whether one of the template parameters ``variables`` is in ``of``."""
    return of.name[1:] in {v.name for v in variables if of.name.startswith("$")} or any(
        _mentions(a, variables) for a in of.args or ())


def _value(of: CppType) -> CppType:
    """``of`` without its reference."""
    return of._replace(marks=of.marks.rstrip("&"))


class _Variable(NamedTuple):
    """A template parameter: ``kind`` is ``type``, ``value`` (``size_t N``;
    a constrained ``Concept T`` is written the same way) or ``other``."""

    name: str
    kind: str
    pack: bool
    default: Optional[str]


@dataclass(frozen=True)
class Place:
    """Where a name is written: the enclosing namespaces and classes, the
    file, the template parameters in scope, and the type aliases the
    enclosing function declares before it, the nearest first: an alias sees
    the ones after it here."""

    scope: tuple[str, ...]
    path: str
    variables: frozenset[str] = frozenset()
    aliases: tuple[tuple[str, str], ...] = ()


@dataclass(eq=False)
class ClassRecord:
    """One class definition. ``pattern`` is a specialization's arguments,
    None for a primary template or a plain class."""

    qualified: str
    template: str
    pattern: Optional[tuple[CppType, ...]]
    variables: tuple[_Variable, ...]
    constrained: bool
    bases: tuple[CppType, ...]
    members: frozenset[str]
    fields: dict[str, CppType]
    place: Place

    def inside(self) -> Place:
        """The place of a name written in the class body."""
        return Place(tuple(split_outside_arguments(self.qualified, "::")), self.place.path, self.place.variables)


class _Match(IntEnum):
    """Whether a type is an instance of a pattern. Of several that must all
    hold, the least is the answer.

    ``UNKNOWN``: the source read here does not say, and it may well be.
    ``UNLIKE``: the two have different names and nothing declares one of
    them, so it may be a typedef for the other: ``nsresult`` and ``HANDLE``."""

    NO = 0
    UNLIKE = 1
    UNKNOWN = 2
    YES = 3


class _Instance(NamedTuple):
    """The class a type names. ``binding`` is what its parameters stand for,
    ``args`` the type's arguments, defaults included.
    ``sure``: a specialization that names the type, or its template, chose
    it (True); it is the primary template by default, and a type nothing
    declares could be another that has a specialization (False); the
    primary template or a plain class, and nothing else it could be (None)."""

    record: ClassRecord
    binding: dict[str, CppType]
    sure: Optional[bool]
    args: tuple[CppType, ...] = ()


class _Block(NamedTuple):
    """What the children of one syntax node declare, in their order: each
    name's types and each type alias, with where the child starts. ``node``
    keeps the tree, so that no later node is given this one's id."""

    node: "tree_sitter.Node"
    types: dict[str, list[tuple[int, CppType]]]
    starts: list[int]
    aliases: list[tuple[str, str]]


class _Parameter(NamedTuple):
    type: CppType
    default: bool
    pack: bool


class _Forward(NamedTuple):
    """``Owner<..>::method(..)`` in a function template's body."""

    owner: CppType
    method: str
    arguments: int


@dataclass(eq=False)
class FunctionRecord:
    """One free function: its parameters, and, for a template, what its body
    forwards to. ``id`` is the symbol the definition is."""

    variables: tuple[_Variable, ...]
    parameters: tuple[_Parameter, ...]
    forwards: tuple[_Forward, ...]
    place: Place
    position: tuple[str, int, int]

    def takes(self, arguments: int) -> bool:
        required = sum(not (p.default or p.pack) for p in self.parameters)
        return required <= arguments and (
            arguments <= len(self.parameters) or any(p.pack for p in self.parameters)
        )


class _Member(NamedTuple):
    """The class whose member a type has, and the positions of that member's
    own specialization for the type."""

    qualified: str
    at: tuple[tuple[str, int, int], ...]


class Reached(NamedTuple):
    """The member a call reaches: ``method`` of the class ``qualified``,
    called with one of ``arguments`` arguments; ``rvalue`` when the value
    forwarded is a temporary or moved from (None: not asked); ``through`` the
    position of the function template that forwards. ``at``: where the member
    specializations of that type (``template <> void Tp<int>::f() {}``) are
    declared, when the member is one."""

    qualified: str
    method: str
    arguments: frozenset[int]
    rvalue: Optional[bool] = None
    through: Optional[tuple[str, int, int]] = None
    at: tuple[tuple[str, int, int], ...] = ()


class _Kind(IntEnum):
    """What a type's outer name is, for which others ``_apart`` can hold it
    to be the same as: ``ANY`` type (``OPAQUE``, a parameter, an alias
    template's result); an ``INTEGER``, by its own or a standard name; a
    ``LITERAL``; a plain name nothing declares (``UNDECLARED``); a class or
    enum the tree ``DECLARED``; any ``OTHER`` (``bool``, ``std::vector<..>``,
    a template nothing declares)."""

    ANY = 0
    INTEGER = 1
    LITERAL = 2
    UNDECLARED = 3
    DECLARED = 4
    OTHER = 5


_Item = TypeVar("_Item")


class _Patterns(Generic[_Item]):
    """The patterns of one template's specializations, each with what it
    stands for (``items``), so that a type is matched against the few it can
    be an instance of and not against each: a traits template has thousands.

    Those are the ones whose first argument has its outer name, or none
    (``ANY``), and those ``_apart`` does not tell from it. For the last only
    the names' kinds and the marks count, so of the patterns alike in them
    two, of different names, stand for all."""

    def __init__(self) -> None:
        self.items: list[tuple[tuple[CppType, ...], _Item]] = []
        self.exact: dict[tuple[CppType, ...], list[_Item]] = {}
        self._lengths: set[int] = set()
        self._named: dict[str, list[tuple[tuple[CppType, ...], _Item]]] = {}
        self._alike: dict[_Kind, dict[object, list[tuple[tuple[CppType, ...], _Item]]]] = {}

    def add(self, pattern: tuple[CppType, ...], item: _Item, kind: _Kind) -> None:
        entry = pattern, item
        self.items.append(entry)
        self.exact.setdefault(pattern, []).append(item)
        if not (pattern and pattern[-1].marks.endswith("...")):
            self._lengths.add(len(pattern))
        if not pattern or kind is _Kind.ANY:
            self._alike.setdefault(_Kind.ANY, {})[len(self.items)] = [entry]
            return
        first = pattern[0]
        self._named.setdefault(first.name, []).append(entry)
        if kind is _Kind.DECLARED:
            return  # no other name is it
        key = first.name.startswith("std::"), first.name.startswith("std::basic_"), first.marks, (
            first.name if kind is _Kind.INTEGER else first.name == "void"), pattern[1:]
        alike = self._alike.setdefault(kind, {}).setdefault(key, [])
        if not alike or (len(alike) == 1 and alike[0][0][0].name != first.name):
            alike.append(entry)

    def against(
        self, given: tuple[CppType, ...], kind: _Kind,
    ) -> Optional[list[tuple[tuple[CppType, ...], _Item]]]:
        """The patterns ``given``, whose first argument is of ``kind``, is to
        be matched against; None where one is of another length (a default
        that is not read), so that none can be ruled out."""
        if self._lengths - {len(given)}:
            return None
        if not given or kind is _Kind.ANY:
            return self.items
        name = given[0].name
        truth = {"true": "1", "false": "0", "1": "true", "0": "false"}.get(name)
        found = [*self._named.get(name, ()), *(self._named.get(truth, ()) if truth else ())]
        kinds = {
            _Kind.INTEGER: (_Kind.ANY, _Kind.UNDECLARED, _Kind.INTEGER),
            _Kind.UNDECLARED: (
                _Kind.ANY, _Kind.UNDECLARED, _Kind.INTEGER, _Kind.LITERAL, _Kind.OTHER),
            _Kind.LITERAL: (_Kind.ANY, _Kind.UNDECLARED, _Kind.OTHER),
        }.get(kind, (_Kind.ANY, _Kind.UNDECLARED, _Kind.LITERAL))
        for other in kinds:
            for alike in self._alike.get(other, {}).values():
                found.extend(
                    entry for entry in alike if other is _Kind.ANY or entry[0][0].name != name)
        return found


@dataclass
class _Template:
    primaries: list[ClassRecord] = field(default_factory=list)
    specializations: _Patterns[ClassRecord] = field(default_factory=_Patterns)
    #: Each specialization of one member alone, by the member: its position.
    members: dict[str, _Patterns[tuple[str, int, int]]] = field(default_factory=dict)
    variables: tuple[_Variable, ...] = ()
    variables_place: Optional[Place] = None


def _members_of(body: "tree_sitter.Node") -> Iterator["tree_sitter.Node"]:
    """A class body's members, those in an ``#if`` block too. Each ``#elif``
    is nested in the one before it, so a long chain is a deep tree."""
    pending = body.children[::-1]
    while pending:
        child = pending.pop()
        if child.type in _BLOCKS:
            pending.extend(reversed(child.children))
        else:
            yield child


def _in_function(node: "tree_sitter.Node") -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type in ("compound_statement", "parameter_list"):
            return True
        parent = parent.parent
    return False


def _declared(declarator: Optional["tree_sitter.Node"], source: bytes) -> tuple[Optional[str], Optional[str]]:
    """``(name, marks)`` of a declarator: ``*&p`` is ``("p", "*&")``. Marks
    None for one that declares no plain object, pointer or reference (an
    array, a function). ``Foo x(a)`` declares the object ``x``."""
    marks, node = "", declarator
    plain = True
    while node is not None:
        if node.type in ("identifier", "field_identifier", "type_identifier"):
            return node_text(node, source), marks if plain else None
        if node.type in ("pointer_declarator", "abstract_pointer_declarator"):
            marks += "*"
        elif node.type in ("reference_declarator", "abstract_reference_declarator"):
            marks += "&&" if any(c.type == "&&" for c in node.children) else "&"
        elif node.type == "function_declarator":
            parameters = node.child_by_field_name("parameters")
            plain = plain and marks == "" and parameters is not None and bool(parameters.named_children)
        elif node.type != "init_declarator":
            plain = False
        node = node.child_by_field_name("declarator") or next(
            (c for c in node.named_children if c.type.endswith(("identifier", "declarator"))), None,
        )
    return None, marks if plain else None


def _written(declaration: "tree_sitter.Node", source: bytes) -> CppType:
    """The type a declaration writes before its declarators."""
    node = declaration.child_by_field_name("type")
    if node is not None and (node.type in _CLASSES or node.type == "enum_specifier"):
        # ``struct Shape x;``: the name it writes.
        defines = any(c.type.endswith("_list") for c in node.children)
        node = None if defines else node.child_by_field_name("name")
    if node is None:
        return OPAQUE
    read = parse_type(node_text(node, source))
    const = any(
        c.type == "type_qualifier" and node_text(c, source) == "const" for c in declaration.children
    )
    return _pointing(read, "", const)


def _declared_type(
    declaration: "tree_sitter.Node", declarator: Optional["tree_sitter.Node"], source: bytes,
) -> CppType:
    _name, marks = _declared(declarator, source)
    return OPAQUE if marks is None else _pointing(_written(declaration, source), marks, False)


def _variables_of(template: "tree_sitter.Node", source: bytes) -> tuple[_Variable, ...]:
    """The parameters of one ``template <..>``."""
    parameters = template.child_by_field_name("parameters")
    found: list[_Variable] = []
    for node in parameters.named_children if parameters is not None else ():
        pack = "variadic" in node.type
        default = node.child_by_field_name("default_type") or node.child_by_field_name("default_value")
        if "type_parameter" in node.type and "template" not in node.type:
            kind = "type"
            named = node.child_by_field_name("name") or next(
                (c for c in node.children if c.type == "type_identifier"), None)
            name = node_text(named, source) if named is not None else None
        elif "parameter_declaration" in node.type and "template" not in node.type:
            kind = "value"
            name, _marks = _declared(node.child_by_field_name("declarator"), source)
        elif node.type == "comment":
            continue
        else:
            # ``template <class> class C``: its name is the last one written.
            kind = "other"
            name = next(
                (node_text(n, source) for n in reversed(list(iter_tree(node)))
                 if n.type == "type_identifier"), None)
        found.append(_Variable(
            name or f"<{len(found)}>", kind, pack,
            node_text(default, source) if default is not None else None,
        ))
    return tuple(found)


def _own_template(node: "tree_sitter.Node", source: bytes) -> tuple[tuple[_Variable, ...], bool]:
    """The template parameters ``node`` is declared with (every ``template
    <..>`` directly around it), and whether a ``requires`` clause or a
    template template parameter constrains it."""
    variables: tuple[_Variable, ...] = ()
    constrained = False
    parent = node.parent
    while parent is not None and parent.type == "template_declaration":
        variables = (*_variables_of(parent, source), *variables)
        constrained = constrained or any(c.type == "requires_clause" for c in parent.children)
        parent = parent.parent
    return variables, constrained or any(v.kind == "other" for v in variables)


def variables_around(
    node: "tree_sitter.Node", source: bytes, ancestors: Optional[CFamilyAncestors] = None,
) -> frozenset[str]:
    """Every template parameter in scope at ``node``."""
    around = c_family_around(node, ancestors)
    return frozenset(
        v.name for a in around if a.type == "template_declaration" for v in _variables_of(a, source))


def _using_target(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The qualified name a using-declaration or a using-directive writes,
    spaces dropped."""
    target = next(
        (c for c in node.children if c.type in ("identifier", "qualified_identifier")), None)
    return "".join(node_text(target, source).split()) if target is not None else None


def _aliases_of(node: "tree_sitter.Node", source: bytes) -> Iterator[tuple[str, str]]:
    """``(name, type text)`` of each alias one declaration declares; a
    using-declaration in a function (``using ns::X;``) is one of ``ns::X``."""
    if node.type == "alias_declaration":
        name, target = node.child_by_field_name("name"), node.child_by_field_name("type")
        if name is not None and target is not None:
            yield node_text(name, source), node_text(target, source)
    elif node.type == "type_definition":
        target = node.child_by_field_name("type")
        for declarator in node.children_by_field_name("declarator"):
            name_text, marks = _declared(declarator, source)
            if target is not None and name_text is not None:
                constness = "const " if any(c.type == "type_qualifier" for c in node.children) else ""
                body = any(c.type.endswith("_list") and c.type != "template_argument_list"
                           for c in target.children)
                named = target.child_by_field_name("name") if target.type in _ELABORATED else None
                itself = named is not None and not marks and node_text(named, source) == name_text
                # ``typedef struct {..} X;`` and C's ``typedef struct X X;``
                # name a class; an array or function alias is a type nothing
                # here reads.
                yield name_text, "?" if marks is None or body or itself else (
                    f"{constness}{node_text(target, source)}{marks}")
    elif node.type == "using_declaration" and all(c.type != "namespace" for c in node.children):
        brought = _using_target(node, source)
        if brought is not None and "::" in brought:
            yield brought.rpartition("::")[2], brought


class CppTemplates:
    """The declarations of one run's C++ files, for the questions of the
    module docstring. ``scope_of(node, source)`` is the analyzer's chain of
    enclosing namespaces and classes, ``name_of(node, source)`` the name it
    gives a class specifier."""

    def __init__(
        self, scope_of: Callable[["tree_sitter.Node", bytes], list[str]],
        name_of: Callable[["tree_sitter.Node", bytes], Optional[str]],
    ) -> None:
        self._scope_of = scope_of
        self._name_of = name_of
        #: Types the tree declares, and types a specialization's arguments
        #: name in full though the tree does not declare them.
        self._types: set[str] = set()
        self._named: set[str] = set()
        self._aliases: dict[str, list[tuple[str, Place]]] = {}
        self._alias_templates: set[str] = set()
        #: What each alias names, once asked; and the aliases being read: one
        #: met again while it is read names itself, which is no type.
        self._meanings: dict[str, CppType] = {}
        self._reading: set[str] = set()
        #: What each question was answered, by what it asks.
        self._found: dict[tuple[str, tuple[str, ...], str], Optional[tuple[str, str]]] = {}
        self._made: dict[CppType, Optional[_Instance]] = {}
        self._holders: dict[tuple[CppType, str], Optional[_Member]] = {}
        self._fields: dict[tuple[CppType, str], CppType] = {}
        self._listed: dict[tuple[str, str], list[str]] = {}
        self._hidden: dict[tuple[str, str], bool] = {}
        self._overloads: dict[tuple[str, str, int, int], list[FunctionRecord]] = {}
        self._spaces: dict[CppType, set[str]] = {}
        self._owners: dict[tuple[str, int, int], list[tuple[CppType, _Forward]]] = {}
        #: The blocks read of the file whose source this is, by node id, and
        #: the types written in its functions.
        self._source: Optional[bytes] = None
        self._ancestors: Optional[CFamilyAncestors] = None
        self._blocks: dict[int, _Block] = {}
        #: What ``auto`` variables its declarations initialize, by node id.
        self._initializers: dict[int, dict[str, Optional["tree_sitter.Node"]]] = {}
        self._local: dict[tuple[CppType, Place], CppType] = {}
        self._classes: dict[str, list[ClassRecord]] = {}
        #: Last names of the templates with a specialization, and each class's
        #: direct bases by full name, once asked.
        self._specialized: set[str] = set()
        self._bases: dict[str, Optional[tuple[tuple[str, bool], ...]]] = {}
        self._outward = 0  # classes whose bases are being read, one for the next
        self._stopped = False  # a name of one was not, for the depth it took
        self._functions: dict[str, list[FunctionRecord]] = {}
        #: Those of internal linkage in a source file (``static``, or in an
        #: unnamed namespace), by that file too: no other file can name them.
        self._file_functions: dict[tuple[str, str], list[FunctionRecord]] = {}
        #: ``template <> void Tp<int>::f()``: the class and the member as
        #: written, the place and the position.
        self._member_specializations: list[
            tuple[CppType, str, Place, tuple[str, int, int]]] = []
        self._wildcards: dict[str, list[str]] = {}
        self._usings: dict[str, dict[str, str]] = {}
        #: A template's parameters, from a declaration without a body too: a
        #: default argument is often written there.
        self._parameters: dict[str, list[tuple[tuple[_Variable, ...], Place]]] = {}
        self._templates: Optional[dict[str, _Template]] = None
        self._forwarders: frozenset[str] = frozenset()

    # -- the run's declarations, across processes -------------------------

    #: The tables ``read_declarations`` fills: the declarations of the files
    #: read so far. Reading only adds to them, and never consults them, so the
    #: tables of two runs of files, merged in file order
    #: (``merge_declarations``), are those of one run over both. Every other
    #: attribute is a memo of answers, built once the run's files are all
    #: read, or the scratch of the file being asked about.
    _DECLARATION_SETS: tuple[str, ...] = ("_types", "_alias_templates", "_specialized")
    _DECLARATION_LISTS: tuple[str, ...] = (
        "_aliases", "_wildcards", "_classes", "_parameters", "_file_functions", "_functions",
    )

    def _init_args(self) -> tuple[object, ...]:
        return (self._scope_of, self._name_of)

    def _declaration_names(self) -> tuple[str, ...]:
        return (
            *self._DECLARATION_SETS, *self._DECLARATION_LISTS,
            "_usings", "_member_specializations",
        )

    def __getstate__(self) -> tuple[tuple[object, ...], dict[str, object]]:
        """The declarations alone (a forked Pass-1 worker sends them back):
        the memos are answers for this process's questions, and the scratch
        holds tree nodes, which do not leave the process."""
        return self._init_args(), {n: getattr(self, n) for n in self._declaration_names()}

    def __setstate__(self, state: tuple[tuple[object, ...], dict[str, object]]) -> None:
        args, tables = state
        self.__init__(*args)  # type: ignore[misc]
        for name, table in tables.items():
            setattr(self, name, table)

    def merge_declarations(self, other: "CppTemplates") -> None:
        """Add ``other``'s declarations, read from files after this one's."""
        for name in self._DECLARATION_SETS:
            getattr(self, name).update(getattr(other, name))
        for name in self._DECLARATION_LISTS:
            mine = getattr(self, name)
            for key, values in getattr(other, name).items():
                mine.setdefault(key, []).extend(values)
        for path, names in other._usings.items():
            self._usings.setdefault(path, {}).update(names)
        self._member_specializations.extend(other._member_specializations)

    # -- reading ---------------------------------------------------------

    def read_declarations(self, node: "tree_sitter.Node", source: bytes, path: str) -> None:
        """Take in one node of ``READ_NODES``."""
        if _in_function(node):
            return
        if node.type == "using_declaration":
            self._read_using(node, source, path)
            return
        scope = self._scope_of(node, source)
        if node.type in _CLASSES:
            self._read_class(node, source, path, scope)
        elif node.type == "enum_specifier":
            name = self._name_of(node, source)
            if name is not None:
                self._types.add("::".join([*scope, name]))
        elif node.type in ("alias_declaration", "type_definition"):
            templated = node.parent is not None and node.parent.type == "template_declaration"
            place = Place(tuple(scope), path, variables_around(node, source))
            for name, target in _aliases_of(node, source):
                qualified = "::".join([*scope, name])
                if templated:
                    self._alias_templates.add(qualified)
                elif target == "?":
                    self._types.add(qualified)
                else:
                    self._aliases.setdefault(qualified, []).append((target, place))
        else:
            self._read_function(node, source, path, scope)

    def _read_using(self, node: "tree_sitter.Node", source: bytes, path: str) -> None:
        target = _using_target(node, source)
        if target is None or (
            node.parent is not None and node.parent.type == "field_declaration_list"
        ):
            return
        written = target.removeprefix("::")
        if any(c.type == "namespace" for c in node.children):
            self._wildcards.setdefault(path, []).append(written)
        else:
            self._usings.setdefault(path, {})[written.rpartition("::")[2]] = written

    def _read_class(
        self, node: "tree_sitter.Node", source: bytes, path: str, scope: list[str],
    ) -> None:
        body = node.child_by_field_name("body")
        variables, constrained = _own_template(node, source)
        place = Place(tuple(scope), path, variables_around(node, source))
        if body is None:
            name_node = node.child_by_field_name("name")
            if (
                name_node is not None and name_node.type == "type_identifier"
                and node.parent is not None and node.parent.type in _DECLARING_PARENTS
            ):
                qualified = "::".join([*scope, node_text(name_node, source)])
                self._types.add(qualified)
                if variables:
                    self._parameters.setdefault(qualified, []).append((variables, place))
            return
        name = self._name_of(node, source)
        if name is None:
            return
        qualified = "::".join([*scope, name])
        outside = mask_type_arguments(name)
        pattern: Optional[tuple[CppType, ...]] = None
        template = qualified
        if outside.endswith(">") and "<" in outside:
            start = outside.rfind("<")
            template = name[:start]
            pattern = parse_type(f"X{name[start:]}").args
            self._specialized.add(template.rpartition("::")[2])
        else:
            self._types.add(qualified)
            if variables:
                self._parameters.setdefault(qualified, []).append((variables, place))
        members: set[str] = set()
        fields: dict[str, CppType] = {}
        for member in _members_of(body):
            while member.type == "template_declaration":
                member = member.named_children[-1]
            if member.type == "using_declaration":
                members.add(node_text(member, source).rstrip("; \n").rpartition("::")[2])
            elif member.type in ("field_declaration", "function_definition", "declaration"):
                for declarator in member.children_by_field_name("declarator"):
                    function = next(
                        (n for n in iter_tree(declarator) if n.type == "function_declarator"), None)
                    if function is not None:
                        named = function.child_by_field_name("declarator")
                        if named is not None:
                            members.add(node_text(named, source))
                        continue
                    field_name, _marks = _declared(declarator, source)
                    if field_name is not None:
                        held = _declared_type(member, declarator, source)
                        seen = fields.setdefault(field_name, held)
                        fields[field_name] = held if seen == held else OPAQUE
        base_clause = next((c for c in node.children if c.type == "base_class_clause"), None)
        bases = tuple(
            parse_type(node_text(c, source))
            for c in (base_clause.named_children if base_clause is not None else ())
            if c.type in ("type_identifier", "qualified_identifier", "template_type")
        )
        self._classes.setdefault(qualified, []).append(ClassRecord(
            qualified, template, pattern, variables, constrained, bases,
            frozenset(members), fields, place,
        ))

    def _read_function(
        self, node: "tree_sitter.Node", source: bytes, path: str, scope: list[str],
    ) -> None:
        """A free function's definition, or the prototype of one that is not
        a template (an overload of a template, which C++ would prefer)."""
        if any(self._classes_around(node)):
            return
        declarator = node.child_by_field_name("declarator")
        while declarator is not None and declarator.type != "function_declarator":
            declarator = declarator.child_by_field_name("declarator") or next(
                (c for c in declarator.named_children if c.type.endswith("declarator")), None)
        named = declarator.child_by_field_name("declarator") if declarator is not None else None
        variables, _constrained = _own_template(node, source)
        position = (path, node.start_point[0] + 1, node.start_point[1])
        if named is not None and not variables and node.parent is not None and (
            node.parent.type == "template_declaration"
        ):
            owner, member = _template_member(named, source)
            if owner is not None:
                self._member_specializations.append(
                    (parse_type(owner), member, Place(tuple(scope), path), position))
        if declarator is None or named is None or named.type != "identifier" or (
            node.type == "declaration" and variables
        ):
            return
        parameter_list = declarator.child_by_field_name("parameters")
        parameters = tuple(
            _Parameter(
                _declared_type(p, p.child_by_field_name("declarator"), source),
                p.type == "optional_parameter_declaration", "variadic" in p.type,
            )
            for p in (parameter_list.named_children if parameter_list is not None else ())
            if "parameter" in p.type
        )
        forwards: list[_Forward] = []
        aliases: list[tuple[str, str]] = []
        body = node.child_by_field_name("body")
        if variables and body is not None:
            for inner in iter_tree(body):
                aliases.extend(_aliases_of(inner, source))
                if inner.type != "call_expression":
                    continue
                owner, method = qualified_callee(inner, source)
                if owner is not None:
                    forwards.append(_Forward(parse_type(owner), method, _argument_count(inner)))
        record = FunctionRecord(
            variables, parameters, tuple(dict.fromkeys(forwards)),
            Place(tuple(scope), path, variables_around(node, source), tuple(reversed(aliases))),
            position,
        )
        full = "::".join([*scope, node_text(named, source)])
        if not path.endswith(HEADERS) and (
            c_family_is_static(node, source) or c_family_in_unnamed_namespace(node)
        ):
            self._file_functions.setdefault((path, full), []).append(record)
        else:
            self._functions.setdefault(full, []).append(record)

    @staticmethod
    def _classes_around(node: "tree_sitter.Node") -> Iterator[bool]:
        parent = node.parent
        while parent is not None:
            yield parent.type in _CLASSES
            parent = parent.parent

    # -- names -----------------------------------------------------------

    def _tables(self) -> dict[str, _Template]:
        """The templates by qualified name, built at the first question, when
        every file is read."""
        if self._templates is not None:
            return self._templates
        tables: dict[str, _Template] = {}
        self._templates = tables
        records = [r for group in self._classes.values() for r in group]
        self._forwarders = frozenset(
            name.rpartition("::")[2] for name, group in (
                *self._functions.items(),
                *((full, group) for (_path, full), group in self._file_functions.items()))
            if any(f.forwards for f in group)
        )
        # A type the tree does not declare, named in full by some
        # specialization: ``TimeStamp`` in ``namespace mozilla`` is the
        # ``mozilla::TimeStamp`` of ``ParamTraits<mozilla::TimeStamp>``.
        pending = [(t, r) for r in records for t in r.pattern or ()]
        while pending:
            named, record = pending.pop()
            pending.extend((t, record) for t in named.args or ())
            plain = named.name.removeprefix("::")
            if "::" in plain and self._find(named.name, record.place) is None:
                self._named.add(plain)
        for before in (self._found, self._bases, self._meanings):
            before.clear()  # answered without those names
        patterns: list[tuple[ClassRecord, tuple[CppType, ...]]] = []
        for record in records:
            if record.pattern is None:
                if record.variables:
                    tables.setdefault(record.qualified, _Template()).primaries.append(record)
                continue
            found = self._find(record.template, record.place)
            record.template = found[1] if found is not None and found[0] == "type" else (
                "::".join([*record.place.scope, record.template]))
            tables.setdefault(record.template, _Template())
            patterns.append((record, tuple(self._canonical(t, record.place) for t in record.pattern)))
        for name, declared in self._parameters.items():
            if name in tables:
                tables[name].variables, tables[name].variables_place = max(
                    declared, key=lambda d: sum(v.default is not None for v in d[0]))
        for record, pattern in patterns:
            table = tables[record.template]
            pattern = self._with_defaults(table, pattern) or pattern
            table.specializations.add(pattern, record, self._kind(pattern))
        for owner, member, place, position in self._member_specializations:
            of = self._canonical(owner, place)
            held = tables.get(of.name)
            if held is not None and of.args is not None:
                pattern = self._with_defaults(held, of.args) or of.args
                held.members.setdefault(member, _Patterns()).add(
                    pattern, position, self._kind(pattern))
        return tables

    def _find(self, name: str, place: Place) -> Optional[tuple[str, str]]:
        """What ``name`` is from ``place``: ``("type" | "alias" |
        "inherited" | "opaque", full name)``, None when the tree does not say.
        A class scope also has the names its bases declare, after its own: an
        alias among them is ``inherited``."""
        asked = name, place.scope, place.path
        if asked not in self._found:
            self._found[asked] = self._look_up(name, place)
        return self._found[asked]

    def _look_up(self, name: str, place: Place) -> Optional[tuple[str, str]]:
        known = self._known
        if name.startswith("::"):
            return known(name[2:])
        for end in range(len(place.scope), -1, -1):
            outer = "::".join(place.scope[:end])
            found = known(f"{outer}::{name}" if outer else name) or self._inherited(outer, name)
            if found is not None:
                return found
        head, separator, rest = name.partition("::")
        imported = self._usings.get(place.path, {}).get(head)
        if imported is not None:
            full = f"{imported}{separator}{rest}"
            return known(full) or ("type", full)
        supplied = {
            found for module in self._wildcards.get(place.path, ())
            for end in range(len(place.scope) + 1)
            if (found := known("::".join([*place.scope[:end], module, name]))) is not None
        }
        return supplied.pop() if len(supplied) == 1 else ("opaque", name) if supplied else None

    def _known(self, full: str) -> Optional[tuple[str, str]]:
        """What the tree declares under this full name."""
        if full in self._aliases:
            return "alias", full
        if full in self._alias_templates:
            return "opaque", full
        return ("type", full) if full in self._types or full in self._named else None

    def _inherited(self, owner: str, name: str) -> Optional[tuple[str, str]]:
        """What ``name`` is as a member of a base of the class ``owner``: the
        nearest base that declares it answers, two that declare it apart are
        ``opaque``. So is a member of a template instance that depends on the
        instance: an alias of its parameter (``_spelled_out``), any member
        where the template has specializations; and any name where the bases
        are too many to read. A base the tree does not define says nothing."""
        for bases in self._levels(owner):
            if bases is None:
                return "opaque", name
            hits = set()
            for base, template in bases:
                found = self._known(f"{base}::{name}")
                if found is None:
                    continue
                if template and base.rpartition("::")[2] in self._specialized:
                    found = "opaque", found[1]
                hits.add(("inherited", found[1]) if found[0] == "alias" else found)
            if hits:
                return hits.pop() if len(hits) == 1 else ("opaque", name)
        return None

    def _levels(self, owner: str) -> Iterator[Optional[list[tuple[str, bool]]]]:
        """The bases of the class ``owner``, nearest level first: full name,
        and whether it is written as a template's instance. Each once; None,
        and no more, past ``_VISITS`` of them and for those ``_bases_of``
        does not read."""
        seen = {owner}
        level = [owner]
        while level:
            read = [self._bases_of(c) for c in level]
            if None in read or len(seen) > _VISITS:
                yield None
                return
            bases = dict.fromkeys(b for group in read for b in group or () if b[0] not in seen)
            level = [name for name, _template in bases]
            seen.update(level)
            yield list(bases)

    def _bases_of(self, owner: str) -> Optional[tuple[tuple[str, bool], ...]]:
        """The direct bases of the class ``owner`` a name in it is looked up
        in: not one that depends on the class's own template parameters. None
        where to read their names takes the bases of more than ``_OUTWARD``
        classes in turn. Those of the classes around ``owner`` are read
        first, the outermost first, so that nesting alone takes no more than
        one."""
        if owner not in self._classes:
            return ()
        if owner not in self._bases:
            segments = split_outside_arguments(owner, "::") if not self._outward else []
            for end in range(1, len(segments)):
                self._bases_of("::".join(segments[:end]))
            self._bases[owner] = ()  # while it is read: ``struct A : A::B``
            self._outward += 1
            depth = self._outward * (_DEPTH // _OUTWARD)  # nothing is read past ``_DEPTH``
            bases = tuple(dict.fromkeys(
                (base.name, base.args is not None)
                for record in self._classes[owner] for written in record.bases
                if (base := self._canonical(written, record.place, depth)) != OPAQUE
                and "$" not in repr(base)
            ))
            self._outward -= 1
            self._bases[owner] = None if self._stopped else bases
            self._stopped = self._stopped and self._outward > 0
        return self._bases[owner]

    def _canonical(self, written: CppType, place: Place, depth: int = 0) -> CppType:
        """``written`` with every name full and every alias replaced; a
        template parameter ``T`` in scope is ``$T``."""
        if written.args is None or not place.aliases:
            return self._spelled_out(written, place, depth)
        # Read once: ``using B = P<A, A>; using C = P<B, B>; ..`` in a function.
        if (written, place) not in self._local:
            self._local[written, place] = self._spelled_out(written, place, depth)
        return self._local[written, place]

    def _spelled_out(self, written: CppType, place: Place, depth: int) -> CppType:
        name = written.name
        if written in (OPAQUE, _ARRAY):
            return written
        if depth > _DEPTH:
            self._stopped = self._outward > 0
            return OPAQUE
        if name in place.variables:
            return written._replace(name=f"${name}") if written.args is None else OPAQUE
        if name.partition("::")[0] in place.variables:
            return OPAQUE
        args = written.args
        if args is not None:
            args = tuple(self._canonical(a, place, depth + 1) for a in args)
        at = next((i for i, (alias, _target) in enumerate(place.aliases) if alias == name), None)
        if at is not None:
            # So few places are asked from, and each answer is kept.
            before = Place(place.scope, place.path, place.variables, place.aliases[at + 1:])
            meant = self._canonical(parse_type(place.aliases[at][1]), before, depth + 1)
            if args is None:
                return _pointing(meant, written.marks, written.const)
            # ``using ns::Tp;`` and then ``Tp<X>``
            return _bounded(written._replace(name=meant.name, args=args)) if (
                meant == CppType(meant.name) != OPAQUE) else OPAQUE
        if name.split(" ", 1)[0] in _FUNDAMENTAL_WORDS or name[0].isdigit():
            return written
        found = self._find(name, place)
        standard = name.removeprefix("::").removeprefix("std::")
        if standard in _INTEGER_NAMES and (
            found is None or found[1].removeprefix("std::") == standard
        ):
            # A header's own ``typedef long long int64_t;`` is one platform's.
            return written._replace(name=standard)
        if found is None:
            return _bounded(written._replace(name=name.removeprefix("::"), args=args))
        kind, full = found
        if kind == "type":
            return _bounded(written._replace(name=full, args=args))
        if kind == "opaque" or args is not None:
            return OPAQUE
        aliased = self._aliased(full, depth)
        if kind == "inherited" and "$" in repr(aliased):
            return OPAQUE  # of the base's own template parameter
        return _pointing(aliased, written.marks, written.const)

    def _aliased(self, full: str, depth: int) -> CppType:
        """The type the alias ``full`` names: each alias is read once.
        ``OPAQUE`` where two declarations of it disagree (``#if`` branches),
        and for one that names itself, directly or through another."""
        if full not in self._meanings:
            if full in self._reading:
                return OPAQUE
            self._reading.add(full)
            targets = {
                self._canonical(parse_type(target), at, depth + 1)
                for target, at in dict.fromkeys(self._aliases[full])
            }
            self._reading.discard(full)
            self._meanings[full] = targets.pop() if len(targets) == 1 else OPAQUE
        return self._meanings[full]

    def _settled(self, of: CppType) -> bool:
        """Whether no type of ``of`` can be another name for a type the tree
        knows under its own: a fundamental type, a class or enum the tree
        declares, a standard class, a standard integer name (``_apart``
        knows which types it may be)."""
        return of != OPAQUE and not self._undeclared(of) and (
            of.args is None or of.name in self._types or of.name.startswith("std::")
        ) and all(self._settled(a) for a in of.args or ())

    def _undeclared(self, of: CppType) -> bool:
        """Whether ``of`` is a plain name nothing read here declares: a class
        or an enum of a header that is not in the tree, or a typedef there."""
        return of.args is None and not (
            of.name in self._types or of.name in self._classes
            or of.name.split(" ", 1)[0] in _FUNDAMENTAL_WORDS
            or of.name in _INTEGER_NAMES or of.name == _ARRAY.name or _is_literal(of.name)
        )

    # -- matching --------------------------------------------------------

    def _closed(self, of: CppType, binding: dict[str, CppType]) -> CppType:
        """``of`` with its template parameters replaced by what ``binding``
        gives them; ``OPAQUE`` for one it does not."""
        if of.name.startswith("$"):
            held = binding.get(of.name[1:], OPAQUE)
            return _bounded(_pointing(held, of.marks.replace("...", ""), of.const))
        if of.args is None:
            return of
        args = tuple(self._closed(a, binding) for a in of.args)
        strips = _QUALIFIER_STRIPPERS.get(of.name)
        if strips is not None and len(args) == 1:
            inner = args[0]
            if strips[0]:
                inner = _value(inner)
            if strips[1] and not inner.marks:
                inner = inner._replace(const=False)
            return _pointing(inner, of.marks, of.const)
        return _bounded(of._replace(args=args))

    def _unify(
        self, pattern: CppType, given: CppType, binding: dict[str, CppType],
        guarded: frozenset[str], *, outer: bool = True,
    ) -> _Match:
        """Whether ``given`` is an instance of ``pattern``, binding its
        parameters. ``guarded`` are the parameters declared ``Name P``: a
        value (``size_t N``), or a type under a constraint, which is not
        judged."""
        if OPAQUE in (pattern, given):
            return _Match.UNKNOWN
        if pattern.name.startswith("$"):
            name, marks = pattern.name[1:], pattern.marks.replace("...", "")
            if not given.marks.endswith(marks) or (pattern.const and not given.const):
                return _Match.UNLIKE if self._undeclared(given) else _Match.NO
            held = given._replace(
                marks=given.marks[:len(given.marks) - len(marks)],
                const=given.const and not pattern.const,
            )
            before = binding.setdefault(name, held)
            if before != held:
                return self._unify(before, held, {}, frozenset())
            return _Match.UNKNOWN if name in guarded and (outer or marks) else _Match.YES
        if pattern.name != given.name:
            return self._apart(pattern, given)
        if (pattern.marks, pattern.const) != (given.marks, given.const):
            return _Match.NO
        return self._unify_all(pattern.args or (), given.args or (), binding, guarded, outer=False)

    def _apart(self, one: CppType, other: CppType) -> _Match:
        """Whether two types of different names may be one type all the same.

        Two names the tree or the language declares are two types. A standard
        integer name is one of its platforms' types (``int32_t`` is ``int``
        or ``long``: ``UNKNOWN``) and no other. A name nothing declares may
        be a typedef: of an integer, of a ``void*``, of a value, of a
        ``std::basic_string<..>`` (``std::string``) often enough to be
        ``UNKNOWN``; of another type the tree does not declare, ``UNLIKE``.
        The tree does not write the typedef, so it is not one of a class the
        tree declares."""
        integers = [
            _INTEGER_NAMES.get(t.name) or frozenset({t.name} if _is_integer(t.name) else ())
            for t in (one, other)
        ]
        if all(integers):
            same = integers[0] & integers[1] and one.marks == other.marks
            return _Match.UNKNOWN if same else _Match.NO
        if _is_literal(one.name) and _is_literal(other.name):
            # ``F<1>`` of a ``bool`` parameter is ``F<true>``.
            same = {one.name, other.name} in ({"true", "1"}, {"false", "0"})
            return _Match.UNKNOWN if same else _Match.NO
        if _is_literal(one.name) or _is_literal(other.name):
            return _Match.UNKNOWN  # a constant, ``std::is_enum_v<T>``
        answer = _Match.NO
        for name, of in ((one, other), (other, one)):
            if _is_result(name):
                return _Match.UNKNOWN
            if not self._undeclared(name) or not of.marks.endswith(name.marks):
                continue
            if _is_integer(of.name) or (
                of.name == "void" and of.marks != name.marks
            ) or (name.name.startswith("std::") and of.name.startswith("std::basic_")):
                return _Match.UNKNOWN
            if of.name not in self._types:
                answer = _Match.UNLIKE
        return answer

    def _unify_all(
        self, patterns: tuple[CppType, ...], given: tuple[CppType, ...],
        binding: dict[str, CppType], guarded: frozenset[str], *, outer: bool = True,
    ) -> _Match:
        if patterns and patterns[-1].marks.endswith("..."):
            patterns = patterns[:-1]
            if len(given) < len(patterns):
                return _Match.NO
            given = given[:len(patterns)]  # the pack takes the rest, unread
        if len(patterns) != len(given):
            return _Match.UNKNOWN
        return min((
            self._unify(p, g, binding, guarded, outer=outer)
            for p, g in zip(patterns, given, strict=True)
        ), default=_Match.YES)

    def _with_defaults(
        self, table: _Template, args: tuple[CppType, ...],
    ) -> Optional[tuple[CppType, ...]]:
        """``args`` and the defaults of the parameters they leave out."""
        if args and args[-1].marks.endswith("..."):
            return args
        binding = dict(zip((v.name for v in table.variables), args, strict=False))
        for variable in table.variables[len(args):]:
            if variable.pack:
                break
            if variable.default is None or table.variables_place is None:
                return None
            args = (*args, self._closed(
                self._canonical(parse_type(variable.default), table.variables_place), binding))
            binding[variable.name] = args[-1]
        return args

    def _kind(self, args: tuple[CppType, ...]) -> _Kind:
        """The kind of the first of ``args``."""
        if not args or args[0] == OPAQUE or args[0].name.startswith("$") or _is_result(args[0]):
            return _Kind.ANY
        name = args[0].name
        if name in _INTEGER_NAMES or _is_integer(name):
            return _Kind.INTEGER
        if _is_literal(name):
            return _Kind.LITERAL
        if self._undeclared(args[0]):
            return _Kind.UNDECLARED
        return _Kind.DECLARED if name in self._types else _Kind.OTHER

    def _instantiate(self, of: CppType) -> Optional[_Instance]:
        if of not in self._made:
            self._made[of] = self._choose(of)
        return self._made[of]

    def _choose(self, of: CppType) -> Optional[_Instance]:
        """The class ``of`` names; None when the source does not say which.
        A template named with no arguments is the one around the name
        (``this``), of unread arguments; where it has specializations, which
        one is not known."""
        table = self._tables().get(of.name)
        if of.args is None:
            plain = self._classes.get(of.name, [])
            one = len(plain) == 1 and (table is None or not table.specializations.items)
            return _Instance(plain[0], {}, None) if one else None
        args = self._with_defaults(table, of.args) if table is not None else None
        if table is None or args is None:
            return None
        explicit = table.specializations.exact.get(args, ())
        if explicit and OPAQUE.name not in repr(args):
            # An explicit specialization is the answer whatever partial ones
            # match; two of one type are the branches of an ``#if``.
            return _Instance(explicit[0], {}, True, args) if len(explicit) == 1 else None
        patterns = table.specializations.against(args, self._kind(args))
        if patterns is None:
            return None
        matched: list[tuple[tuple[CppType, ...], ClassRecord, dict[str, CppType]]] = []
        unlike = False
        for pattern, record in patterns:
            binding: dict[str, CppType] = {}
            guarded = frozenset(v.name for v in record.variables if v.kind != "type")
            answer = self._unify_all(pattern, args, binding, guarded)
            if answer is _Match.UNKNOWN or (answer is _Match.YES and record.constrained):
                return None
            if answer is _Match.YES:
                matched.append((pattern, record, binding))
            unlike = unlike or answer is _Match.UNLIKE
        if matched:
            most = matched[0]
            for other in matched:
                if self._narrower(other[0], most):
                    most = other
            if not all(o is most or (
                self._narrower(most[0], o) and not self._narrower(o[0], most)) for o in matched):
                return None
            pattern, record, binding = most
            named = any(not p.name.startswith("$") for p in pattern)  # not ``Tr<T*>``
            return _Instance(record, binding, named or not unlike, args)
        if len(table.primaries) != 1:
            return None
        primary = table.primaries[0]
        doubted = unlike or (bool(table.specializations.items) and not self._settled(of))
        return _Instance(
            primary, dict(zip((v.name for v in primary.variables), args, strict=False)),
            False if doubted else None, args)

    def _narrower(
        self, pattern: tuple[CppType, ...],
        other: tuple[tuple[CppType, ...], ClassRecord, dict[str, CppType]],
    ) -> bool:
        """Whether every type ``pattern`` matches, ``other`` matches too."""
        def fixed(of: CppType) -> CppType:
            return of._replace(
                name=of.name.replace("$", "#"),
                args=None if of.args is None else tuple(fixed(a) for a in of.args),
            )
        return self._unify_all(
            other[0], tuple(fixed(p) for p in pattern), {}, frozenset()) is _Match.YES

    def _declaring(
        self, of: CppType, wanted: Callable[[ClassRecord], bool],
    ) -> Optional[_Instance]:
        """The one class that declares what ``wanted`` asks of ``of``: its
        own, or of its bases, each instantiated with the arguments the class
        below writes. A base is visited once, whatever the paths to it.

        None where several do, past ``_VISITS`` bases, and where the way
        there is not sure: past a primary template taken by default
        (``_Instance.sure``), only a specialization that names the type makes
        it so."""
        start = self._instantiate(of)
        if start is None:
            return None
        found: list[_Instance] = []
        pending = [start._replace(sure=start.sure is not False)]
        seen: set[CppType] = set()
        while pending:
            here = pending.pop()
            if wanted(here.record):
                found.append(here)
                continue
            for written in here.record.bases:
                base = self._closed(self._canonical(written, here.record.place), here.binding)
                if base in seen:
                    continue
                seen.add(base)
                if len(seen) > _VISITS:
                    return None
                made = self._instantiate(base)
                if made is not None:
                    pending.append(made if made.sure is not None else made._replace(sure=here.sure))
        return found[0] if len(found) == 1 and found[0].sure else None

    def _member(self, owner: CppType, method: str) -> Optional[_Member]:
        if (owner, method) not in self._holders:
            self._holders[owner, method] = self._holder(owner, method)
        return self._holders[owner, method]

    def _holder(self, owner: CppType, method: str) -> Optional[_Member]:
        """The class whose ``method`` ``owner`` has."""
        found = self._declaring(owner, lambda r: method in r.members)
        if found is None:
            return None
        table = self._tables().get(found.record.template, _Template())
        alone = table.members.get(method)
        if alone is None:
            return _Member(found.record.qualified, ())
        at = alone.exact.get(found.args, [])
        others = alone.against(found.args, self._kind(found.args))
        if not at and (others is None or any(
            self._unify_all(args, found.args, {}, frozenset()) is not _Match.NO for args, _at in others
        )):
            return None
        return _Member(found.record.qualified, tuple(at))

    # -- questions -------------------------------------------------------

    def defines(self, qualified: str) -> bool:
        """Whether the tree has a class definition of this full name."""
        return qualified in self._classes

    def specialized(self, owner: CppType, place: Place) -> bool:
        """Whether the class template ``owner`` writes has a specialization
        in the tree, of itself or of a member."""
        table = self._tables().get(self._canonical(owner, place).name)
        return table is not None and bool(table.specializations.items or table.members)

    def possible(self, owner: CppType, method: str, place: Place) -> list[str]:
        """The qualified names of the classes ``owner::method`` can mean: the
        primary template and each specialization that declares ``method``."""
        name = self._canonical(owner, place).name
        if (name, method) not in self._listed:
            table = self._tables().get(name, _Template())
            records = [*table.primaries, *(r for _pattern, r in table.specializations.items)]
            self._listed[name, method] = [r.qualified for r in records if method in r.members]
        return self._listed[name, method]

    def member_called(self, owner: str, method: str, arguments: int, place: Place) -> Optional[Reached]:
        """What ``owner::method(..)``, ``owner`` written with arguments,
        reaches."""
        of = self._closed(self._canonical(parse_type(owner), place), {})
        member = self._member(of, method)
        if member is None:
            return None
        return Reached(member.qualified, method, frozenset({arguments}), at=member.at)

    def forwards(self, name: str) -> bool:
        """Whether some function template of this last name forwards."""
        self._tables()
        return name in self._forwarders

    def forwarded(
        self, name: str, explicit: Optional[tuple[str, ...]],
        arguments: list["tree_sitter.Node"], place: Place, source: bytes,
    ) -> Optional[Reached]:
        """What a call ``name<explicit..>(arguments..)`` reaches through the
        function template it means, when that forwards to a member of a class
        template its parameters select."""
        given = [self.type_of(a, place, source) for a in arguments]
        taking = list(dict.fromkeys(
            f for full in self._functions_meant(name, place, [g[0] for g in given])
            for f in self._taking(full, place.path, len(arguments), len(explicit or ()))))
        if len(taking) != 1 or not taking[0].forwards:
            return None
        function = taking[0]
        binding = self._deduce(function, explicit, given, place)
        reached: set[tuple[Optional[_Member], str]] = set()
        counts: set[int] = set()
        for owner, forward in self._chosen_by_the_call(function):
            closed = self._closed(owner, binding)
            reached.add((self._member(closed, forward.method), forward.method))
            counts.add(forward.arguments)
            if len(reached) > 1:
                break
        if len(reached) != 1:
            return None
        member, method = reached.pop()
        if member is None:
            return None
        return Reached(
            member.qualified, method, frozenset(counts),
            not given[-1][1] if given else None, function.position, member.at,
        )

    def _chosen_by_the_call(self, function: FunctionRecord) -> list[tuple[CppType, _Forward]]:
        """What ``function`` forwards to by the types of its arguments, with
        the class each names."""
        if function.position not in self._owners:
            owners = [(self._canonical(f.owner, function.place), f) for f in function.forwards]
            self._owners[function.position] = [
                (owner, f) for owner, f in owners if _mentions(owner, function.variables)]
        return self._owners[function.position]

    def _file_of(self, full: str, path: str) -> str:
        """``path`` where that file has functions of its own of this full
        name, else ``""``: what is asked of the name there is asked alike
        from every other file."""
        return path if (path, full) in self._file_functions else ""

    def _functions_seen(self, full: str, path: str) -> Iterator[FunctionRecord]:
        """The functions of this full name that the file ``path`` can name."""
        yield from self._file_functions.get((path, full), ())
        yield from self._functions.get(full, ())

    def _taking(self, full: str, path: str, arguments: int, explicit: int) -> list[FunctionRecord]:
        """The functions of this full name that take so many arguments, so
        many template arguments written: two at most, as many as it takes to
        know that the call has no one answer here."""
        asked = full, self._file_of(full, path), arguments, explicit
        if asked not in self._overloads:
            self._overloads[asked] = [
                f for f in self._functions_seen(full, path)
                if f.takes(arguments) and explicit <= len(f.variables)][:2]
        return self._overloads[asked]

    def _functions_meant(self, name: str, place: Place, given: list[CppType]) -> list[str]:
        """The full names of the overloads ``name`` means: those of the
        nearest enclosing scope that declares it, else of the file's
        using-declarations and directives; with them, for a name written alone, those of the
        namespaces of the arguments' types (argument-dependent lookup). A
        member of the caller's class, its own or inherited, hides them all."""
        named: Optional[list[str]] = None
        for end in range(len(place.scope), -1, -1):
            outer = "::".join(place.scope[:end])
            full = f"{outer}::{name}" if outer else name
            if named is None and (full in self._functions or self._file_of(full, place.path)):
                named = [full]
            if outer in self._classes and self._hides(outer, name):
                return []
        if named is None:
            used = self._usings.get(place.path, {}).get(name)
            named = [used] if used is not None else [
                f"{s}::{name}" for s in self._wildcards.get(place.path, ())]
        if "::" not in name:
            named += [f"{s}::{name}" if s else name for g in given for s in self._spaces_of(g)]
        return list(dict.fromkeys(named))

    def _hides(self, owner: str, name: str) -> bool:
        """Whether the class ``owner`` has a member of this name, or may."""
        if (owner, name) not in self._hidden:
            self._hidden[owner, name] = any(
                c is None or any(name in r.members for r in self._classes.get(c, ()))
                for c in self._lineage(owner))
        return self._hidden[owner, name]

    def _lineage(self, owner: str) -> Iterator[Optional[str]]:
        """The class ``owner`` and each of its bases; None for those that are
        not read."""
        yield owner
        for bases in self._levels(owner):
            yield from (name for name, _template in bases) if bases is not None else [None]

    def _spaces_of(self, of: CppType) -> set[str]:
        """The namespaces argument-dependent lookup reads for an argument of
        this type: its own, its bases', its template arguments'."""
        if of not in self._spaces:
            self._spaces[of] = self._read_spaces(of)
        return self._spaces[of]

    def _read_spaces(self, of: CppType) -> set[str]:
        found: set[str] = set()
        for name in filter(None, self._lineage(of.name)):
            segments = split_outside_arguments(name, "::")[:-1]
            while segments and "::".join(segments) in self._types:
                segments.pop()  # a class around it
            if segments or name in self._types:
                found.add("::".join(segments))
        return found.union(*(self._spaces_of(a) for a in of.args or ()))

    def _deduce(
        self, function: FunctionRecord, explicit: Optional[tuple[str, ...]],
        given: list[tuple[CppType, bool]], place: Place,
    ) -> dict[str, CppType]:
        """The template arguments of a call, by parameter name; a parameter
        the call does not settle is left out or ``OPAQUE``."""
        binding = {
            v.name: self._closed(self._canonical(parse_type(text), place), {})
            for v, text in zip(function.variables, explicit or (), strict=False)
        }
        stated = frozenset(binding)
        for parameter, (held, lvalue) in zip(function.parameters, given, strict=False):
            pattern = self._canonical(parameter.type, function.place)
            if parameter.pack or pattern.name[1:] in stated:
                continue
            if pattern.name.startswith("$") and pattern.marks == "&&" and not pattern.const:
                # A forwarding reference: ``T&`` for an lvalue.
                deduced = {pattern.name[1:]: _pointing(_value(held), "&" if lvalue else "", False)}
                sure = True
            else:
                deduced = {}
                value = _value(held)
                if (pattern.const or "&" not in pattern.marks) and not value.marks:
                    value = value._replace(const=pattern.const)
                sure = self._unify(_value(pattern), value, deduced, frozenset()) is _Match.YES
            for variable in function.variables:
                if not _mentions(pattern, (variable,)):
                    continue
                answer = deduced.get(variable.name, OPAQUE) if sure else OPAQUE
                if binding.setdefault(variable.name, answer) != answer:
                    binding[variable.name] = OPAQUE
        return binding

    # -- the type of an argument -------------------------------------------

    def type_of(
        self, node: "tree_sitter.Node", place: Place, source: bytes, depth: int = 0,
    ) -> tuple[CppType, bool]:
        """The declared type of an expression, and whether it is an lvalue;
        ``OPAQUE`` when no declaration read here says."""
        kind = node.type
        if depth > _DEPTH:
            return OPAQUE, True
        if kind == "parenthesized_expression" and len(node.named_children) == 1:
            return self.type_of(node.named_children[0], place, source, depth + 1)
        if kind in ("true", "false"):
            return CppType("bool"), False
        if kind == "this":
            own = self._own_class(place)
            return (CppType(own, None, "*") if own is not None else OPAQUE), False
        if kind == "identifier":
            return self._variable(node, place, source), True
        if kind == "pointer_expression":
            inner, _lvalue = self.type_of(node.named_children[-1], place, source, depth + 1)
            inner = _value(inner)
            if inner == OPAQUE:
                return OPAQUE, True
            if node.children[0].type == "&":
                return _pointing(inner, "*", False), False
            return self._pointee(inner), True
        if kind == "field_expression":
            return self._field(node, place, source, depth + 1), True
        if kind == "cast_expression":
            target = node.child_by_field_name("type")
            return self._stated(target, place, source), False
        if kind == "call_expression":
            return self._call_type(node, place, source, depth + 1)
        return OPAQUE, True

    def _stated(
        self, target: Optional["tree_sitter.Node"], place: Place, source: bytes,
    ) -> CppType:
        written = node_text(target, source) if target is not None else ""
        return self._closed(self._canonical(parse_type(written), place), {})

    def _call_type(
        self, node: "tree_sitter.Node", place: Place, source: bytes, depth: int,
    ) -> tuple[CppType, bool]:
        """A named cast is its target type; ``std::move(x)`` and
        ``std::forward<T>(x)`` are ``x``. Any other call is not read."""
        function = node.child_by_field_name("function")
        if function is not None and function.type == "field_expression":
            return OPAQUE, False  # its text is the whole chain before it
        arguments = call_arguments(node)
        text = "".join(node_text(function, source).split()) if function is not None else ""
        name = mask_type_arguments(text).partition("<")[0]
        if name in _CASTS and function is not None:
            listed = function.child_by_field_name("arguments")
            target = listed.named_children[0] if listed is not None and listed.named_children else None
            stated = self._stated(target, place, source)
            return stated, stated.marks.endswith("&")
        if name == "std::move" and len(arguments) == 1:
            return _value(self.type_of(arguments[0], place, source, depth)[0]), False
        return OPAQUE, False

    def _field(
        self, node: "tree_sitter.Node", place: Place, source: bytes, depth: int,
    ) -> CppType:
        """The declared type of ``x.f`` / ``p->f``, ``const`` with its object."""
        argument, named = node.child_by_field_name("argument"), node.child_by_field_name("field")
        if argument is None or named is None or named.type != "field_identifier":
            return OPAQUE
        owner = _value(self.type_of(argument, place, source, depth)[0])
        if any(c.type == "->" for c in node.children):
            owner = self._pointee(owner)
        return self._field_of(owner, node_text(named, source))

    def _pointee(self, held: CppType) -> CppType:
        """What a value of type ``held`` points to; ``CppReceivers`` adds the
        classes that act as pointers."""
        return held._replace(marks=held.marks[:-1]) if held.marks.endswith("*") else OPAQUE

    def _field_of(self, owner: CppType, name: str) -> CppType:
        if (owner, name) not in self._fields:
            found = self._declaring(owner, lambda r: name in r.fields) if not owner.marks else None
            held = OPAQUE
            if found is not None:
                written = self._canonical(found.record.fields[name], found.record.inside())
                held = _pointing(self._closed(written, found.binding), "", owner.const)
            self._fields[owner, name] = held
        return self._fields[owner, name]

    def _variable(self, node: "tree_sitter.Node", place: Place, source: bytes) -> CppType:
        """The declared type of the name ``node``: the nearest declaration
        before it in the blocks around it, a parameter, else a data member of
        the class the caller belongs to."""
        name = node_text(node, source)
        outermost = node
        for block, start in self._blocks_around(node, source):
            outermost = block.node
            declared = block.types.get(name, [])
            before = bisect_left(declared, start, key=lambda d: d[0])
            if before:
                return self._closed(self._canonical(declared[before - 1][1], place), {})
        if outermost.type != "function_definition":
            return OPAQUE
        own = self._own_class(place)
        return self._field_of(CppType(own), name) if own is not None else OPAQUE

    def _blocks_around(
        self, node: "tree_sitter.Node", source: bytes,
    ) -> Iterator[tuple[_Block, int]]:
        """The syntax nodes around ``node`` up to its function's definition,
        or the file's, the nearest first, with where the child that holds it
        starts: what stands before ``node`` in a block is what starts before
        that child. Each is read once: a function can make thousands of
        calls."""
        child = node
        for parent in self._around(node, source):
            if parent.id not in self._blocks:
                self._blocks[parent.id] = _read_block(parent, source)
            yield self._blocks[parent.id], child.start_byte
            if parent.type == "function_definition":
                return
            child = parent

    def _around(self, node: "tree_sitter.Node", source: bytes) -> list["tree_sitter.Node"]:
        """The syntax nodes around ``node``, the nearest first. With the
        first one of another file, what was read of the last goes."""
        if source is not self._source or self._ancestors is None:
            self._source = source
            self._blocks.clear()
            self._local.clear()
            self._initializers.clear()
            self._ancestors = CFamilyAncestors(c_family_root(node))
        return self._ancestors(node)

    def place_of_call(
        self, call: "tree_sitter.Node", source: bytes, scope: tuple[str, ...], path: str,
    ) -> Place:
        """The place of a call written in ``scope``, with the type aliases
        its function declares before it, the nearest first."""
        aliases: list[tuple[str, str]] = []
        outermost = call
        for block, start in self._blocks_around(call, source):
            outermost = block.node
            aliases.extend(reversed(block.aliases[:bisect_left(block.starts, start)]))
        if outermost.type != "function_definition":
            aliases = []  # the file's own, which ``_find`` knows in full
        return Place(scope, path, variables_around(call, source, self._ancestors), tuple(aliases))

    def _own_class(self, place: Place) -> Optional[str]:
        """The class a member function's place is in. Parse recovery can drop
        a namespace around the class's definition, so the longest suffix of
        the scope that is a class answers."""
        suffixes = ("::".join(place.scope[start:]) for start in range(len(place.scope)))
        return next((s for s in suffixes if s in self._classes), None)


#: What can hold the declaration of a name used after it in the same parent:
#: a statement's own head (``if (T x = ..)``, ``for (T x : xs)``, ``catch (T
#: x)``), a function's or lambda's parameters, an ``#if`` block.
_DECLARATION_HOLDERS = _BLOCKS | {
    "condition_clause", "init_statement", "parameter_list", "abstract_function_declarator",
    "function_declarator", "pointer_declarator", "reference_declarator",
    "lambda_capture_specifier", "lambda_declarator",
}


_DECLARATIONS = frozenset({
    "declaration", "parameter_declaration", "optional_parameter_declaration",
    "variadic_parameter_declaration",
})


def _bound_names(declarator: "tree_sitter.Node", source: bytes) -> Optional[list[str]]:
    """The names of a structured binding (``auto& [a, b]``), whose types are
    not written; None for any other declarator."""
    bound = declarator
    while bound.type in ("init_declarator", "reference_declarator"):
        bound = bound.child_by_field_name("declarator") or bound.named_children[0]
    if bound.type != "structured_binding_declarator":
        return None
    return [node_text(n, source) for n in iter_tree(bound) if n.type == "identifier"]


def _read_block(parent: "tree_sitter.Node", source: bytes) -> _Block:
    """What each child of ``parent`` declares for what stands after it."""
    types: dict[str, list[tuple[int, CppType]]] = {}
    starts: list[int] = []
    aliases: list[tuple[str, str]] = []
    looped = parent.child_by_field_name("declarator") if parent.type == "for_range_loop" else None
    for child in parent.children:
        declared: dict[str, CppType] = {}
        named: dict[str, str] = {}
        for holder, declarator, node in _declarators(child, looped):
            if declarator is None:
                for name, text in (*_aliases_of(node, source), *_local_class(node, source)):
                    named[name] = text if named.get(name, text) == text else "?"
                if node.type == "lambda_capture_initializer":
                    declared[node_text(node, source).split("=")[0].strip(" &")] = OPAQUE
                continue
            bound = _bound_names(declarator, source)
            name_text = _declared(declarator, source)[0]
            held = OPAQUE if bound is not None or "variadic" in holder.type else (
                _declared_type(holder, declarator, source))
            for name in bound if bound is not None else [name_text] if name_text else []:
                declared[name] = held if declared.get(name, held) == held else OPAQUE
        for name, held in declared.items():
            types.setdefault(name, []).append((child.start_byte, held))
        starts.extend([child.start_byte] * len(named))
        aliases.extend(named.items())
    return _Block(parent, types, starts, aliases)


def _declarators(
    child: "tree_sitter.Node", looped: Optional["tree_sitter.Node"],
) -> Iterator[tuple["tree_sitter.Node", Optional["tree_sitter.Node"], "tree_sitter.Node"]]:
    """``(declaration, declarator, declaration)`` of each name ``child``
    declares, in the nodes that hold declarations for what follows them
    (``_DECLARATION_HOLDERS``), and ``(node, None, node)`` of each other node
    there. ``looped`` is the declarator of the ``for (T x : xs)`` that
    ``child`` is a part of."""
    if looped is not None and looped == child and child.parent is not None:
        yield child.parent, child, child
        return
    pending = [child]
    while pending:
        node = pending.pop()
        if node.type in _DECLARATIONS:
            for declarator in node.children_by_field_name("declarator"):
                yield node, declarator, node
        elif node.type in _DECLARATION_HOLDERS:
            pending.extend(reversed(node.children))
        else:
            yield node, None, node


def _local_class(node: "tree_sitter.Node", source: bytes) -> Iterator[tuple[str, str]]:
    """``(name, "?")`` of a class or an enum declared in a function: a type
    of its own, not the one of its name outside."""
    parent = node.parent
    named = node.child_by_field_name("name") if node.type in _ELABORATED else None
    if named is not None and parent is not None and parent.type in _BLOCKS | {"compound_statement"}:
        yield node_text(named, source), "?"


def call_arguments(call: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The argument expressions a call writes."""
    listed = call.child_by_field_name("arguments")
    return [c for c in listed.named_children if c.type != "comment"] if listed is not None else []


def _argument_count(call: "tree_sitter.Node") -> int:
    return len(call_arguments(call))


def qualified_callee(call: "tree_sitter.Node", source: bytes) -> tuple[Optional[str], str]:
    """``("IPC::Tp<X>", "f")`` for ``IPC::Tp<X>::f(..)``: the owner of a call
    qualified by a template written with arguments; ``(None, "")`` for any
    other call."""
    function = call.child_by_field_name("function")
    return _template_member(function, source) if function is not None else (None, "")


def _template_member(name: "tree_sitter.Node", source: bytes) -> tuple[Optional[str], str]:
    """``("IPC::Tp<X>", "f")`` for the name ``IPC::Tp<X>::f``."""
    last: Optional["tree_sitter.Node"] = name
    owned = False
    while last is not None and last.type == "qualified_identifier":
        scope = last.child_by_field_name("scope")
        owned = scope is not None and scope.type == "template_type"
        last = last.child_by_field_name("name")
    if not owned or last is None:
        return None, ""
    owner = source[name.start_byte:last.start_byte].decode("utf-8", errors="replace").rstrip()
    named = last.child_by_field_name("name") if last.type == "template_function" else last
    return owner.removesuffix("::").rstrip(), node_text(named if named is not None else last, source)


def explicit_arguments(call: "tree_sitter.Node", source: bytes) -> Optional[tuple[str, ...]]:
    """The template arguments a call of a function template writes:
    ``("nsresult",)`` for ``IPC::ReadParam<nsresult>(reader)``."""
    last = call.child_by_field_name("function")
    while last is not None and last.type == "qualified_identifier":
        last = last.child_by_field_name("name")
    listed = last.child_by_field_name("arguments") if (
        last is not None and last.type == "template_function") else None
    if listed is None:
        return None
    return tuple(node_text(c, source) for c in listed.named_children if c.type != "comment")
