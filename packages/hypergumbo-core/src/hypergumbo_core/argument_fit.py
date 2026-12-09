# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does an argument fit a parameter? The judgment the overload choice reads.

Among overloads that take a call's argument count equally well
(``overload_arity.best_by_arity``), the call's arguments say which one is
meant: ``set("foo", "bar")`` is not ``set(byte[], byte[])``. This module
answers, for one argument a call states (``meta["arguments"]``,
:mod:`hypergumbo_core.arguments`) and one parameter a candidate declares
(``meta["parameters"]``, ``overload_arity.parameter_entry``), one of four
verdicts; ``overload_arity.best_by_arguments`` turns the verdicts into the
choice (ADR-0064, "Step 1 after the rollout", rulings 2 and 4).

THE VERDICTS.

* ``EXACT``: the argument's type and the parameter's are the same
  declaration (each resolved from its own place: the argument's from the
  caller's file, the parameter's from the callee's), or the same builtin
  name of the language; type arguments and a nullable mark are removed
  first. A lambda against a parameter written as a function type is
  ``EXACT`` too: a lambda's own type is one, so among ``(String, () ->
  List<T>)`` and ``(String, List<T>)`` the call ``check("x") { .. }`` takes
  the first, and among ``(Interceptor)`` and ``((Chain) -> Response)`` a
  lambda takes the function type, not the SAM conversion.
* ``FITS``: the language converts the one to the other with no cast:
  a widening or a boxing its table states, a top type (``Object``, ``Any``,
  ``object``), a repository type to one of its ancestors.
* ``MISMATCH``: DEFINITE, or it is not said. An overload is dropped only on
  this (ruling 4). The cases, each for a language with a table:

  (a) both are builtin value / string / array types and the table relates
      them by no conversion (``String`` against ``byte[]``, ``int`` against
      ``String``, an array against a builtin that is not an array);
  (b) the argument is a builtin and the parameter names a repository
      declaration: no builtin type is a repository type;
  (c) both name repository declarations, different ones, and the
      parameter's is not among the argument's ancestors, walked to the end;
  (d) the argument names a repository declaration and the parameter a
      builtin value / string / array type;
  (e) the null literal against a primitive (not when the parameter is
      written nullable); a lambda against a builtin, or against a repository
      CLASS (not an interface); in Swift, a closure against what
      :func:`takes_closure` refuses, a repository type's name settling
      nothing, or against a function type of another parameter count than
      the one it states, unless that type takes one parameter ("ARGUMENTS
      BOUND BY LABEL");
  (f) two of the language's library delegate families (C# ``Action<..>``,
      ``Func<..>``; the table's ``delegates``, a name no repository
      declaration means) of another family or another parameter count
      (``Action<A, B>`` against ``Action<A, B, C>`` or ``Func<A, B>``): no
      conversion exists between two delegate types; a lambda stating its
      parameter count (``arity``) against such a delegate of another count.
  (g) in a language that writes function types (the table's flag; Kotlin
      ``(A) -> B``), a function type against a builtin or an array, either
      way round.

  In a language with user-defined implicit conversions (C# ``implicit
  operator``; the table's flag) (b), (c) and (d) answer ``UNKNOWN``.
* ``UNKNOWN``: everything else. A parameter type that is a type parameter
  (``T``), that means no declaration and is no builtin (a library's type),
  that is absent, or that two declarations may mean; an argument nothing is
  stated about; an ancestor walk cut short (``ancestors`` answers ``None``).

THE TABLES (:data:`TABLES`). Data, keyed by the call's language, not code
per language: the builtin names and their qualified aliases, the
primitives (which no null reaches), the top types, the implicit conversions
between builtins, the names that are arrays, how a variadic parameter's
type is written and whether a lone argument there may be the array, the
flag for user-defined conversions, the delegate families (rule (f)),
whether function types are written with an arrow (rule (g)), the
declaration kinds that record no supertypes, and two Swift flags:
arguments bind by label, and a member's modifiers screen the calls that
reach it (``overload_arity.reaches``). A language with no table is judged by the
default: ``EXACT`` when both name the same repository declaration, else
``UNKNOWN``, so nothing is ever dropped in it. A table's presence is itself
a fact (:func:`judges`): its language chooses overloads by their
parameters' types, so a choice the count and the types leave open is a tie
the callers (``linkers.inherited_calls``, ``linkers.method_call_recovery``)
keep unresolved; Scala's table
judges nothing and exists for that alone.

Two entries are wider than a plain reading of the language's conversion
rules, on purpose, because a stated type does not say it came from a
literal: Kotlin's integer literal takes the expected type (``f(1)`` calls
``f(x: Long)``), and C#'s constant ``int`` converts to the smaller integer
types. An ``Int`` argument is therefore never a definite mismatch for a
``Long`` parameter: a wider table can only answer ``FITS`` where
``MISMATCH`` might have been true, which drops nothing that is right.

HOW ARGUMENTS MEET PARAMETERS (:func:`verdicts`). By position; a labelled
argument by the parameter's NAME (a label no parameter has is ``UNKNOWN``,
not a mismatch); a variadic parameter takes every argument from its
position on, each judged against its element type, and a lone argument
there also against the array itself (``f(String... xs)`` called with a
``String[]``), the better verdict standing; the parameter marked
``receiver`` is skipped for a call written on a receiver.

ARGUMENTS BOUND BY LABEL (:func:`bindings`; Swift, the table's
``binds_by_label``). A Swift argument meets the parameter its EXTERNAL label
names, in declaration order (a ``_`` parameter takes an unlabelled one), a
defaulted or variadic parameter may be passed over, and the unlabelled
trailing closure binds forward to the next parameter that can take a
closure (:func:`takes_closure`: a function type yes; a builtin value type,
an array, a dictionary, a tuple, ``some P`` / ``any P`` no; a name the
spelling does not settle, either way), passing over a defaulted or
variadic one when a later parameter requires an argument (SE-0286's
backward-compatible rule: ``sheet(isPresented: x) { }`` binds ``content``,
not ``onDismiss``). A candidate no binding takes is a
``MISMATCH``; otherwise each argument is judged against the parameter it
binds. Swift states no argument types (a Swift literal takes the type its
context expects), so the verdicts it gets are about closures, ``Any`` and
key paths: every value but the null literal ``FITS`` ``Any``; a key-path
literal ``FITS`` a type whose name ends in ``KeyPath``; a closure against a
function type ``EXACT`` where the parameter counts agree or the closure
states none, ``MISMATCH`` where they differ (``UNKNOWN`` when the function
type takes one parameter, which may be a tuple the closure destructures),
against what :func:`takes_closure` refuses (a builtin value type, an array,
a tuple, ``some P`` / ``any P``) ``MISMATCH``, and against any other name
``UNKNOWN``: a repository struct's name, seen from
the callee's place, may be a generic parameter or a typealias of the callee's
type, and the symbol states neither. ``swift.py``'s own initializer choice
asks the same :func:`takes_closure` with what the analyzer knows of the name.
A closure entry says whether it was written trailing (``trailing``); where it
does not, the last unlabelled closure that only labelled closures follow is
bound both ways. ``swift.py``'s own initializer choice calls the same
:func:`binds`.

WHAT IS PASSED IN. Which declaration a written name means, and a type's
ancestors, are the shared pass's answers (``linkers.inherited_calls``:
``_type_meant`` from each side's own place, the inheritance index). They
reach this module as the :class:`TypeWorld` callables, so it imports no
linker. An argument entry may carry :data:`MEANT_KEY`, the declarations an
origin the pass typed already means (from the CALLEE's place, where its
return type is written); it is never written to a map.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Optional

EXACT: Final[str] = "exact"
FITS: Final[str] = "fits"
UNKNOWN: Final[str] = "unknown"
MISMATCH: Final[str] = "mismatch"

#: Better verdicts rank higher (a variadic lone argument takes the better).
_RANK: Final[dict[str, int]] = {MISMATCH: 0, UNKNOWN: 1, FITS: 2, EXACT: 3}

#: The in-memory key of an argument entry whose type the pass resolved
#: itself (an origin typed from its callee's return type): a :class:`Meant`.
MEANT_KEY: Final[str] = "_meant"


@dataclass(frozen=True)
class Meant:
    """Which repository declarations a written type name means.

    ``ids`` empty: none (a builtin, a library's type). ``one``: the ids are
    declarations of ONE type (a partial class is several); ``False`` when
    the name may mean either of two types."""

    ids: frozenset[str]
    one: bool = True


#: The name means no repository declaration.
NOT_DECLARED: Final[Meant] = Meant(frozenset())


@dataclass(frozen=True)
class TypeWorld:
    """The shared pass's answers this module asks for.

    ``argument_type(written)``: what a type written at the CALL means, from
    the caller's place; ``parameter_type(written, callee)``: what a type
    written in a candidate's declaration means, from the callee's place.
    Each ``None`` when it cannot tell. ``ancestors(ids)``: every ancestor of
    the type, walked to the end, or ``None`` when the walk was cut short or
    a base the repository may declare did not resolve. ``is_class(ids)``: the
    type is a class (a lambda cannot be one), not an interface."""

    argument_type: Callable[[str], Optional[Meant]]
    parameter_type: Callable[[str, Any], Optional[Meant]]
    ancestors: Callable[[frozenset[str]], Optional[frozenset[str]]]
    is_class: Callable[[frozenset[str]], bool]


@dataclass(frozen=True)
class LanguageTypes:
    """One language's table (module docstring, "THE TABLES")."""

    builtins: frozenset[str]
    primitives: frozenset[str]
    top: frozenset[str]
    converts: Mapping[str, frozenset[str]]
    #: Names that are arrays as written without ``[]`` (Kotlin ``IntArray``).
    array_names: frozenset[str] = frozenset()
    #: Qualified spellings of a builtin and the name the table uses.
    aliases: Mapping[str, str] = field(default_factory=dict)
    #: A variadic parameter's ``type`` is the array (C# ``params T[] xs``),
    #: not the element (Java ``T... xs``, Kotlin ``vararg xs: T``).
    variadic_written_as_array: bool = False
    #: A lone argument at a variadic parameter may be the array itself.
    variadic_takes_array: bool = True
    #: User-defined implicit conversions exist (C# ``implicit operator``).
    implicit_operators: bool = False
    #: The library's delegate families, by name, each with what its type
    #: argument count adds to give its parameter count (C# ``Action<A, B>``
    #: takes 2, ``Func<A, B>`` 1: its last argument is the result); rule (f).
    delegates: Mapping[str, int] = field(default_factory=dict)
    #: The language writes function types with an arrow (Kotlin ``(A) -> B``):
    #: :func:`_function_type`.
    function_types: bool = False
    #: Declaration kinds whose producer records no supertypes: a type of such
    #: a kind has ancestors nothing can walk, so rule (c) cannot say what it
    #: is not (Kotlin ``object Gzip : Interceptor``; C# ``struct S : I``).
    kinds_without_bases: frozenset[str] = frozenset()
    #: Arguments meet parameters by the declaration's EXTERNAL labels, in
    #: declaration order, a trailing closure binding forward (Swift:
    #: :func:`bindings`), not by position and parameter name.
    binds_by_label: bool = False
    #: A member's modifiers say which calls can reach it (Swift:
    #: ``overload_arity.reaches``): a type member (``static`` / ``class``)
    #: only a call on the type, an instance member only a call on a value,
    #: a ``private`` / ``fileprivate`` one only a call in its own file.
    screens_members: bool = False


def _all(*names: str) -> frozenset[str]:
    return frozenset(names)


_JAVA_NUMERIC_WIDER: Final[dict[str, frozenset[str]]] = {
    "byte": _all("short", "int", "long", "float", "double"),
    "short": _all("int", "long", "float", "double"),
    "char": _all("int", "long", "float", "double"),
    "int": _all("long", "float", "double"),
    "long": _all("float", "double"),
    "float": _all("double"),
    "double": frozenset(),
    "boolean": frozenset(),
}
_JAVA_BOXES: Final[dict[str, str]] = {
    "byte": "Byte", "short": "Short", "char": "Character", "int": "Integer",
    "long": "Long", "float": "Float", "double": "Double", "boolean": "Boolean",
}


def _java_converts() -> dict[str, frozenset[str]]:
    """Widening primitive conversions, boxing, and unboxing followed by a
    widening (JLS 5.3, method invocation contexts)."""
    converts: dict[str, frozenset[str]] = {}
    for primitive, wider in _JAVA_NUMERIC_WIDER.items():
        box = _JAVA_BOXES[primitive]
        converts[primitive] = wider | {box}
        converts[box] = wider | {primitive}
    return converts


_KOTLIN_INTEGERS: Final[frozenset[str]] = _all("Byte", "Short", "Int", "Long")
_KOTLIN_ARRAYS: Final[frozenset[str]] = _all(
    "Array", "IntArray", "LongArray", "ShortArray", "ByteArray", "CharArray",
    "FloatArray", "DoubleArray", "BooleanArray", "UIntArray", "ULongArray",
    "UShortArray", "UByteArray",
)

_CSHARP_ALIASES: Final[dict[str, str]] = {
    f"{prefix}{system}": alias
    for system, alias in {
        "Int32": "int", "Int64": "long", "Int16": "short", "Byte": "byte",
        "SByte": "sbyte", "UInt32": "uint", "UInt64": "ulong", "UInt16": "ushort",
        "Char": "char", "Single": "float", "Double": "double", "Decimal": "decimal",
        "Boolean": "bool", "String": "string", "Object": "object",
    }.items()
    for prefix in ("", "System.")
}
#: C# implicit numeric conversions (spec 10.2.3), and the implicit constant
#: expression conversion of an ``int`` constant to the smaller integer types
#: (module docstring: a stated ``int`` may be a literal).
_CSHARP_CONVERTS: Final[dict[str, frozenset[str]]] = {
    "sbyte": _all("short", "int", "long", "float", "double", "decimal"),
    "byte": _all("short", "ushort", "int", "uint", "long", "ulong", "float", "double",
                 "decimal"),
    "short": _all("int", "long", "float", "double", "decimal"),
    "ushort": _all("int", "uint", "long", "ulong", "float", "double", "decimal"),
    "int": _all("long", "float", "double", "decimal", "sbyte", "byte", "short",
                "ushort", "uint", "ulong"),
    "uint": _all("long", "ulong", "float", "double", "decimal"),
    "long": _all("float", "double", "decimal", "ulong"),
    "ulong": _all("float", "double", "decimal"),
    "char": _all("ushort", "int", "uint", "long", "ulong", "float", "double", "decimal"),
    "float": _all("double"),
}

#: Swift's standard value types a closure can never be passed as.
_SWIFT_BUILTINS: Final[frozenset[str]] = _all(
    "Int", "Int8", "Int16", "Int32", "Int64", "UInt", "UInt8", "UInt16", "UInt32",
    "UInt64", "Float", "Double", "Bool", "String", "Substring", "Character",
    "StaticString",
)

#: The tables, keyed by the call's language (``type_visibility.call_language``).
TABLES: Final[dict[str, LanguageTypes]] = {
    "java": LanguageTypes(
        builtins=frozenset(_JAVA_NUMERIC_WIDER) | frozenset(_JAVA_BOXES.values()) | {"String"},
        primitives=frozenset(_JAVA_NUMERIC_WIDER),
        top=_all("Object"),
        converts=_java_converts(),
        aliases={f"java.lang.{name}": name for name in
                 (*_JAVA_BOXES.values(), "String", "Object")},
    ),
    "kotlin": LanguageTypes(
        builtins=_all("Byte", "Short", "Int", "Long", "Float", "Double", "Char",
                      "Boolean", "String", "UByte", "UShort", "UInt", "ULong"),
        primitives=_all("Byte", "Short", "Int", "Long", "Float", "Double", "Char",
                        "Boolean"),
        top=_all("Any"),
        converts={"Int": _KOTLIN_INTEGERS - {"Int"}},
        array_names=_KOTLIN_ARRAYS,
        aliases={f"kotlin.{name}": name for name in
                 ("Byte", "Short", "Int", "Long", "Float", "Double", "Char",
                  "Boolean", "String", "Any", "Array")},
        variadic_takes_array=False,
        function_types=True,
        kinds_without_bases=_all("object"),
    ),
    "csharp": LanguageTypes(
        builtins=frozenset(_CSHARP_ALIASES.values()) - {"object"},
        primitives=frozenset(_CSHARP_CONVERTS) | {"double", "decimal", "bool"},
        top=_all("object", "dynamic"),
        converts=_CSHARP_CONVERTS,
        aliases=_CSHARP_ALIASES,
        variadic_written_as_array=True,
        implicit_operators=True,
        delegates={"Action": 0, "Func": -1, "System.Action": 0, "System.Func": -1},
        kinds_without_bases=_all("struct"),
    ),
    # Swift states no argument TYPES (every Swift literal takes the type the
    # context expects, ``ExpressibleBy...Literal``), only labels and closures:
    # its table says what a closure can be passed as and how labels bind.
    "swift": LanguageTypes(
        builtins=_SWIFT_BUILTINS,
        primitives=_SWIFT_BUILTINS,
        top=_all("Any"),
        converts={},
        aliases={f"Swift.{name}": name for name in (*_SWIFT_BUILTINS, "Any")},
        variadic_takes_array=False,
        function_types=True,
        binds_by_label=True,
        screens_members=True,
    ),
    # Scala states no arguments (``scala.py`` writes no ``meta["arguments"]``),
    # so this table judges nothing: every call it has is ``arguments``
    # ``None`` and keeps its candidates. Its being here is what the tie rule
    # reads (:func:`judges`): Scala chooses among a type's overloads by their
    # first clause's parameter types, so overloads the count leaves several
    # of are a tie. ``implicit_operators``: Scala has user-defined implicit
    # conversions, so (b), (c) and (d) could say nothing even if it stated
    # types.
    "scala": LanguageTypes(
        builtins=frozenset(),
        primitives=frozenset(),
        top=frozenset(),
        converts={},
        implicit_operators=True,
    ),
}


def judges(language: str) -> bool:
    """Whether ``language`` has a table: the languages whose same-named
    members of one type are overloads chosen by their parameters' types, in
    which a choice the types leave open is a tie (``overload_arity``)."""
    return language in TABLES


# ---------------------------------------------------------------------------
# One type, classified.
# ---------------------------------------------------------------------------

_ARRAY = "array"
_BUILTIN = "builtin"
_TOP = "top"
_REPOSITORY = "repository"
_FUNCTION = "function"
_UNKNOWN = "unknown"


@dataclass(frozen=True)
class _Type:
    """A written type, classified: ``kind`` one of the five above; ``name``
    the builtin or top name, or an array's element type as written;
    ``meant`` a repository type's declarations; ``nullable`` the mark."""

    kind: str
    name: str = ""
    meant: Meant = NOT_DECLARED
    nullable: bool = False


def _without_nullable(written: str) -> tuple[str, bool]:
    text = written.strip()
    if text.endswith(("?", "!")):
        return text[:-1].rstrip(), text.endswith("?")
    return text, False


def _head(written: str) -> str:
    """The name without type arguments (``List<String>`` is ``List``)."""
    return written.split("<", 1)[0].strip()


def _group_end(text: str) -> int:
    """Where the ``(`` that opens ``text`` is closed."""
    depth = 0
    for index, ch in enumerate(text):
        depth += (ch == "(") - (ch == ")")
        if depth == 0:
            return index
    return -1  # pragma: no cover - a written type's parentheses balance


def _function_type(text: str) -> bool:
    """Is ``text`` a function type as Kotlin writes it: an arrow outside
    every bracket (``(A) -> B``, ``suspend () -> T``, ``T.() -> R``), the
    whole type perhaps in parentheses (``((A) -> B)``)? An arrow inside type
    arguments (``List<() -> Unit>``) is the element's."""
    while text.startswith("(") and _group_end(text) == len(text) - 1:
        text = text[1:-1].strip()
    return _top_arrow(text) >= 0


def _closure_against(arity: Any, written: str) -> str:
    """A Swift closure that states its parameter count (``arity``) against a
    function type: EXACT where the counts agree or the closure states none,
    MISMATCH where they differ -- but for one parameter, which may be a tuple
    the closure destructures (``{ a, b in }`` for ``((A, B)) -> R``): not
    known."""
    taking = _function_parameter_count(written)
    if not isinstance(arity, int) or taking is None or arity == taking:
        return EXACT
    return UNKNOWN if taking == 1 else MISMATCH


def _function_parameter_count(written: str) -> Optional[int]:
    """How many parameters a function type written ``written`` takes
    (``(A, B) throws -> R`` 2, ``() -> Void`` 0), its attributes, an
    optional mark and enclosing parentheses looked through; ``None`` where
    the spelling shows no parameter list."""
    text = written.strip()
    while text.startswith("@"):
        text = text.split(None, 1)[1] if " " in text else ""
    text = _without_nullable(text)[0]
    while text.startswith("(") and _group_end(text) == len(text) - 1:
        text = text[1:-1].strip()
    arrow = _top_arrow(text)
    if arrow < 0 or not text.startswith("("):
        return None
    inner = text[1:_group_end(text)].strip()
    if not inner:
        return 0
    depth, count = 0, 1
    for ch in inner:
        if ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
        elif ch == "," and depth == 0:
            count += 1
    return count


def _top_arrow(text: str) -> int:
    """Where the ``->`` outside every bracket of ``text`` starts; -1 if none."""
    depth = 0
    for i, ch in enumerate(text):
        if ch in "(<[":
            depth += 1
        elif ch in ")>]" and not (ch == ">" and text[i - 1:i] == "-"):
            depth -= 1
        elif ch == "-" and text[i + 1:i + 2] == ">" and depth == 0:
            return i
    return -1


def _classify(
    written: str,
    table: Optional[LanguageTypes],
    resolve: Callable[[str], Optional[Meant]],
    meant: Optional[Meant] = None,
) -> _Type:
    """What ``written`` is: an array, a builtin, a top type, a repository
    type, or not known. ``resolve`` says which declarations a name means
    from the side's own place; ``meant``, when given, is that answer
    already."""
    text, nullable = _without_nullable(written)
    if table is not None and table.function_types and _function_type(text):
        return _Type(_FUNCTION, nullable=nullable)
    if table is not None and text.endswith("[]"):
        return _Type(_ARRAY, text[:-2].strip(), nullable=nullable)
    head = _head(text)
    if table is not None:
        head = table.aliases.get(head, head)
        if head in table.array_names:
            return _Type(_ARRAY, text, nullable=nullable)
        if head in table.primitives:
            return _Type(_BUILTIN, head, nullable=nullable)
    found = meant if meant is not None else resolve(text)
    if found is not None and found.ids:
        return _Type(_REPOSITORY, meant=found, nullable=nullable)
    if table is not None and head in table.top:
        return _Type(_TOP, head, nullable=nullable)
    if table is not None and head in table.builtins:
        return _Type(_BUILTIN, head, nullable=nullable)
    return _Type(_UNKNOWN, head, nullable=nullable)


def _arrays(argument: _Type, parameter: _Type, table: LanguageTypes) -> str:
    """Two arrays. The same written type is ``EXACT``; element types that are
    builtins of the language and differ are a ``MISMATCH`` (an ``int[]`` is
    no ``long[]``); an array of references to an array of the top type
    ``FITS`` (Java's array covariance); anything else is not known."""
    if argument.name == parameter.name:
        return EXACT
    if argument.name in table.array_names or parameter.name in table.array_names:
        return MISMATCH if _head(argument.name) != _head(parameter.name) else UNKNOWN
    a_elem, p_elem = _without_nullable(argument.name)[0], _without_nullable(parameter.name)[0]
    a_elem, p_elem = table.aliases.get(a_elem, a_elem), table.aliases.get(p_elem, p_elem)
    if p_elem in table.top and a_elem not in table.primitives:
        return FITS
    if a_elem in table.builtins and p_elem in table.builtins:
        return MISMATCH
    return UNKNOWN


def _judge(
    argument: _Type, parameter: _Type, table: Optional[LanguageTypes], world: TypeWorld,
) -> str:
    """The verdict for two classified types (module docstring)."""
    if argument.kind == _REPOSITORY and parameter.kind == _REPOSITORY:
        a, p = argument.meant, parameter.meant
        if a.one and p.one and a.ids & p.ids:
            return EXACT
        if table is None or not (a.one and p.one):
            return UNKNOWN
        ancestors = world.ancestors(a.ids)
        if ancestors is None:
            return UNKNOWN
        if p.ids & ancestors:
            return FITS
        return UNKNOWN if table.implicit_operators else MISMATCH  # (c)
    if table is None or _UNKNOWN in (argument.kind, parameter.kind):
        return UNKNOWN
    if parameter.kind == _TOP:
        return EXACT if argument.kind == _TOP and argument.name == parameter.name else FITS
    if argument.kind == _TOP:
        return UNKNOWN
    if _FUNCTION in (argument.kind, parameter.kind):
        # A function type is no builtin and no array; whether a class or
        # another function type is one is not known here.
        return MISMATCH if {argument.kind, parameter.kind} & {_BUILTIN, _ARRAY} else UNKNOWN
    if argument.kind == _BUILTIN and parameter.kind == _BUILTIN:
        if argument.name == parameter.name:
            return EXACT
        return FITS if parameter.name in table.converts.get(argument.name, ()) else MISMATCH
    if argument.kind == _ARRAY and parameter.kind == _ARRAY:
        return _arrays(argument, parameter, table)
    if argument.kind in (_ARRAY, _BUILTIN) and parameter.kind in (_ARRAY, _BUILTIN):
        return MISMATCH  # (a): an array against a builtin that is not one
    # One side a repository type, the other a builtin or an array: (b), (d).
    return UNKNOWN if table.implicit_operators else MISMATCH


def _type_argument_count(written: str) -> int:
    """How many type arguments ``written`` gives its head, at the top level
    (``Func<A, Dictionary<B, C>>`` 2; ``Action`` 0)."""
    inner = written.split("<", 1)[1].rsplit(">", 1)[0] if "<" in written else ""
    if not inner.strip():
        return 0
    depth, count = 0, 1
    for ch in inner:
        if ch in "<([":
            depth += 1
        elif ch in ">)]":
            depth -= 1
        elif ch == "," and depth == 0:
            count += 1
    return count


def _delegate(classified: _Type, written: str, table: Optional[LanguageTypes]) -> Optional[
    tuple[str, int],
]:
    """A library delegate family of the table and the parameter count it
    takes (rule (f)), for a type no repository declaration means; ``None``
    for any other type."""
    if table is None or classified.kind != _UNKNOWN:
        return None
    text = _without_nullable(written)[0]
    head = _head(text)
    if head not in table.delegates:
        return None
    family = head.rsplit(".", 1)[-1]
    return family, _type_argument_count(text) + table.delegates[head]


def _is_any(written: str, table: LanguageTypes) -> bool:
    """Is ``written`` the language's top type itself (``Any``, ``Any?``,
    ``Swift.Any``), not a composition with it (``Any & Sendable``)?"""
    bare = written.strip().rstrip("?!").strip()
    return table.aliases.get(bare, bare) in table.top


def fits(
    argument: Mapping[str, Any],
    parameter_type: Optional[str],
    *,
    language: str,
    world: TypeWorld,
    callee: Any = None,
) -> str:
    """The verdict for one argument entry against one parameter type as the
    callee declares it (``None``: the declaration states none)."""
    if not parameter_type:
        return UNKNOWN
    table = TABLES.get(language)
    parameter = _classify(
        parameter_type, table, lambda written: world.parameter_type(written, callee),
    )
    if "type" in argument:
        written = argument["type"]
        stated = argument.get(MEANT_KEY)
        kind = _classify(written, table, world.argument_type,
                         stated if isinstance(stated, Meant) else None)
        verdict = _judge(kind, parameter, table, world)
        given, taking = _delegate(kind, written, table), _delegate(
            parameter, parameter_type, table)
        if verdict == UNKNOWN and given is not None and taking is not None and given != taking:
            return MISMATCH  # (f)
        return verdict
    if table is None:
        return UNKNOWN
    shape = argument.get("shape")
    if table.binds_by_label and shape != "null" and _is_any(parameter_type, table):
        return FITS  # Swift: every value, a closure included, converts to ``Any``
    if shape == KEY_PATH_SHAPE:
        return FITS if table.binds_by_label and names_a_key_path(parameter_type) else UNKNOWN
    if shape == "null":
        return (
            MISMATCH if parameter.kind == _BUILTIN and parameter.name in table.primitives
            and not parameter.nullable else UNKNOWN
        )
    if shape == "lambda":
        if parameter.kind == _FUNCTION:
            if table.binds_by_label:
                return _closure_against(argument.get("arity"), parameter_type)
            return EXACT  # a lambda's own type is a function type
        if table.binds_by_label:
            # Swift: the one answer the init choice also asks (``takes_closure``),
            # here with nothing known of a name: a closure is a definite
            # MISMATCH only for a builtin value type, an array, a tuple or a
            # protocol the spelling settles. A repository struct's NAME
            # settles nothing from the callee's place: a generic parameter of
            # the callee or of its type (``on<Value>(_: Value)``,
            # ``struct Box<Value>``), or a typealias the type declares
            # (``typealias Handler = () -> Void``), may share it, and no fact
            # on the symbol says so (Swift writes neither its generic
            # parameters' names nor its typealiases; ``type_arity`` counts,
            # it does not name).
            return MISMATCH if takes_closure(parameter_type, language) is False else UNKNOWN
        if parameter.kind in (_BUILTIN, _ARRAY):
            return MISMATCH
        if parameter.kind == _REPOSITORY and parameter.meant.one and world.is_class(
            parameter.meant.ids,
        ):
            return MISMATCH
        taking = _delegate(parameter, parameter_type, table)
        arity = argument.get("arity")
        if taking is not None and isinstance(arity, int) and arity != taking[1]:
            return MISMATCH  # (f)
    return UNKNOWN


# ---------------------------------------------------------------------------
# Arguments to parameters.
# ---------------------------------------------------------------------------

def _variadic_forms(entry: Mapping[str, Any], table: Optional[LanguageTypes]) -> tuple[
    Optional[str], Optional[str],
]:
    """A variadic parameter's element type and its array type, as written."""
    written = entry.get("type")
    if not isinstance(written, str) or not written:
        return None, None
    if table is not None and table.variadic_written_as_array:
        text = written.strip()
        return (text[:-2].strip() if text.endswith("[]") else None), text
    array = f"{written}[]" if table is not None and table.variadic_takes_array else None
    return written, array


def parameter_types(
    arguments: Sequence[Mapping[str, Any]],
    parameters: Sequence[Any],
    *,
    language: str,
    on_receiver: bool = False,
) -> list[list[str]]:
    """For each argument, the parameter types it is judged against (the
    better verdict stands); ``[]`` when no parameter type is known for it
    (module docstring, "HOW ARGUMENTS MEET PARAMETERS")."""
    table = TABLES.get(language)
    params = [
        p for p in parameters
        if isinstance(p, dict) and not (on_receiver and p.get("receiver"))
    ]
    by_name = {p.get("name"): p for p in params if p.get("name")}
    variadic_at = next((i for i, p in enumerate(params) if p.get("variadic")), None)
    paired: list[list[str]] = []
    for position, argument in enumerate(arguments):
        label = argument.get("label")
        if label is not None:
            target = by_name.get(label)
            at = params.index(target) if target is not None else None
        else:
            at = (
                min(position, variadic_at) if variadic_at is not None
                else position if position < len(params) else None
            )
            target = params[at] if at is not None else None
        if target is None:
            paired.append([])
            continue
        if target.get("variadic"):
            element, array = _variadic_forms(target, table)
            lone = label is not None or (at is not None and len(arguments) - at == 1)
            paired.append([t for t in (element, array if lone else None) if t])
            continue
        written = target.get("type")
        paired.append([written] if isinstance(written, str) and written else [])
    return paired


def verdicts(
    arguments: Sequence[Mapping[str, Any]],
    parameters: Sequence[Any],
    *,
    language: str,
    world: TypeWorld,
    callee: Any = None,
    on_receiver: bool = False,
    labels: Optional[Sequence[Any]] = None,
) -> list[str]:
    """One verdict per argument against a candidate's ``parameters``.

    In a language whose arguments bind by label (the table's
    ``binds_by_label``), ``labels`` are the candidate's external labels
    (``meta["arg_labels"]``): each argument is judged against the parameter
    :func:`bindings` gives it, the binding with no ``MISMATCH`` and the most
    ``EXACT`` verdicts standing. A candidate no binding takes is one
    ``MISMATCH`` per argument, one at least, so a call of no argument is
    dropped too; one whose labels are not recorded is ``UNKNOWN`` throughout.
    """
    table = TABLES.get(language)
    if table is not None and table.binds_by_label:
        return _verdicts_by_label(
            arguments, parameters, labels, language=language, world=world, callee=callee,
        )
    judged: list[str] = []
    for argument, types in zip(arguments, parameter_types(
        arguments, parameters, language=language, on_receiver=on_receiver,
    ), strict=True):
        judged.append(max(
            (fits(argument, t, language=language, world=world, callee=callee) for t in types),
            key=_RANK.__getitem__, default=UNKNOWN,
        ))
    return judged


# ---------------------------------------------------------------------------
# Arguments bound by label (Swift).
# ---------------------------------------------------------------------------

#: :func:`bindings`' ``trailing`` when the caller does not say which argument
#: is the trailing closure: it is read from the list's shape.
UNSTATED: Final[int] = -1


@dataclass(frozen=True)
class Binding:
    """One way a call's arguments bind a candidate's parameters:
    ``positions[i]`` the parameter argument ``i`` takes; ``exact`` when every
    parameter takes an argument (none left to its default, no variadic one
    empty)."""

    positions: tuple[int, ...]
    exact: bool


#: What a caller knows of a type NAME a parameter is written with
#: (:func:`takes_closure`'s ``named``): ``False`` when no closure can be a
#: value of it, ``None`` when nothing is known.
Named = Callable[[str], Optional[bool]]


@dataclass(frozen=True)
class _Param:
    label: Optional[str]
    skippable: bool
    variadic: bool
    takes_closure: Optional[bool]


def takes_closure(
    written: Optional[str], language: str = "swift", *, named: Optional[Named] = None,
) -> Optional[bool]:
    """Can a parameter written ``written`` take a closure, as far as its
    spelling says? ``True`` for a function type (attributes and an optional
    mark looked through: ``@escaping (A) -> B``, ``((A) -> B)?``);
    ``False`` for a builtin value type of the language, an array, a
    dictionary, a tuple, an opaque or existential protocol (``some P``,
    ``any P``, ``P & Q``: a closure conforms to no protocol, ``Any`` and
    ``Sendable`` aside); ``None`` (not known) for a name the spelling does
    not settle -- a type parameter, a type alias, a repository type -- and
    for no type at all. An ``@autoclosure () -> R`` parameter takes an
    expression of type ``R`` (:func:`_argument_side`), so it is ``R`` that
    is asked.

    ``named``: what the caller knows of such a name (its last segment, no
    type arguments: ``Value`` for ``Mod.Value<Int>?``), asked only for one:
    ``False`` where the name is a class, struct or enum the run declares (a
    closure is no value of it), ``None`` where it may be anything."""
    table = TABLES.get(language)
    text = _argument_side(written)
    if not text or table is None:
        return None
    while text.startswith("@"):
        text = text.split(None, 1)[1] if " " in text else ""
    text = _without_nullable(text)[0]
    if not text:
        return None
    if _function_type(text):
        return True
    if text.startswith(("some ", "any ")):
        return None if text[4:].strip() in ("Any", "Sendable") else False
    if text.startswith(("[", "(")) or "&" in text:
        return False
    head = _head(text)
    if table.aliases.get(head, head) in table.builtins:
        return False
    return named(head.rsplit(".", 1)[-1]) if named is not None else None


def _trailing_of(arguments: Sequence[Mapping[str, Any]]) -> Optional[int]:
    """The argument that may be an unlabelled trailing closure when the call
    does not say: the last unlabelled closure that only labelled closures
    follow (a call's trailing closures come last, the first unlabelled)."""
    for index in range(len(arguments) - 1, -1, -1):
        entry = arguments[index]
        if entry.get("shape") != LAMBDA_SHAPE:
            return None
        if entry.get("label") is None:
            return index
    return None


def _stated_trailing(arguments: Sequence[Mapping[str, Any]]) -> Optional[int]:
    """The trailing closure the arguments STATE (``trailing`` on a closure
    entry, :mod:`hypergumbo_core.arguments`): its index, ``None`` when every
    closure says it is not one, :data:`UNSTATED` when none says either."""
    said = [(i, a["trailing"]) for i, a in enumerate(arguments) if "trailing" in a]
    if not said:
        return UNSTATED
    return next((i for i, is_trailing in said if is_trailing), None)


#: The shape of a closure argument (``arguments.LAMBDA``; read here by value
#: so this module imports nothing of the fact's writer).
LAMBDA_SHAPE: Final[str] = "lambda"
#: The shape of a Swift key-path literal (``arguments.KEY_PATH``).
KEY_PATH_SHAPE: Final[str] = "key_path"


def names_a_key_path(written: str) -> bool:
    """Does the written parameter type's head NAME end in ``KeyPath``
    (``KeyPath<R, V>``, ``WritableKeyPath``, ``Swift.PartialKeyPath<R>?``,
    TCA's ``CaseKeyPath<Action, Void>``)? Then a key-path literal is a known
    fit for it (:func:`fits`).

    LEXICAL: the name is read, never resolved. ``CaseKeyPath`` is a library
    typealias the repository does not declare, so no declaration could be
    looked up; and a repository type merely named ``...KeyPath`` would be
    read the same way. That is safe because of the direction the verdict
    is used in. A key-path literal's ``FITS`` only ever keeps a candidate
    in: it is never a ``MISMATCH`` (nothing is dropped), never ``EXACT``
    (``overload_arity.best_by_arguments`` chooses on ``EXACT`` alone), and
    :func:`shown` reads it as not known, so the count's preference
    (``overload_arity.best_by_arity_shown``, which the pass and
    ``swift.py``'s in-file constructions both ask, and whose rule
    ``swift.py``'s ``_swift_not_outranked`` repeats for a delegation, reading
    :func:`shown` too) and a favoured overload setting a disfavoured
    one aside (``overload_arity.without_disfavoured``) never rest on it.
    Its one effect: a disfavoured overload taking a key path is not set
    aside by a favoured one whose fit for the literal is unknown, and the
    two are left a tie (TCA's ``store.send(\\.path)`` beside
    ``send(_: Action)`` and the disfavoured ``send(_: CaseKeyPath<..>)``)."""
    text = written.strip()
    while text.startswith("@"):
        text = text.split(None, 1)[1] if " " in text else ""
    text = _without_nullable(text)[0]
    if text.startswith(("[", "(")):
        return False  # an array, a dictionary, a tuple or a function type
    return _head(text).rsplit(".", 1)[-1].endswith("KeyPath")


def shown(
    arguments: Sequence[Mapping[str, Any]], found: Sequence[str],
) -> list[str]:
    """The verdicts ``found`` for ``arguments`` as evidence that a candidate
    takes the call: a key-path literal's ``FITS`` read as ``UNKNOWN``, since
    it is lexical and may only keep a candidate in (:func:`names_a_key_path`);
    every other verdict as found."""
    # ``found`` may be longer than ``arguments``: a call no binding takes is
    # one ``MISMATCH`` even with no argument (:func:`verdicts`).
    return [
        UNKNOWN if verdict == FITS and at < len(arguments)
        and arguments[at].get("shape") == KEY_PATH_SHAPE else verdict
        for at, verdict in enumerate(found)
    ]


def bindings(
    arguments: Sequence[Mapping[str, Any]],
    labels: Any,
    parameters: Any,
    *,
    trailing: Optional[int] = UNSTATED,
    language: str = "swift",
    named: Optional[Named] = None,
) -> Optional[list[Binding]]:
    """Every way the arguments bind the parameters by Swift's rule, or
    ``None`` when the candidate does not record its labels and parameters
    one to one (nothing can be said).

    THE RULE (SE-0286, forward scan). Arguments are matched in order to
    parameters in declaration order. An argument matches the next parameter
    whose external label is its label (``None`` both for an unlabelled
    argument and for a ``_`` parameter); a parameter passed over must have a
    default or be variadic, or the binding fails. A variadic parameter takes
    every unlabelled argument after its first. The unlabelled TRAILING
    closure (``trailing``, an index) matches the next parameter that can take
    a closure (:func:`takes_closure`), whatever its label: a parameter that
    cannot is passed over when it has a default and fails the binding when
    it does not; one whose spelling does not say is either taken or, when it
    has a default, passed over (both bindings are returned). Parameters left
    after the last argument must have defaults or be variadic. A closure in
    parentheses binds by its label as any argument does, and not to a
    parameter that cannot take a closure.

    ``trailing``: the index of the unlabelled trailing closure, ``None`` for
    a call that writes none, :data:`UNSTATED` when the caller does not know.
    Then the arguments' own ``trailing`` flags say it where they are stated
    (:func:`_stated_trailing`: the Swift analyzer states one on every closure
    entry); where no closure says either, the candidate argument
    (:func:`_trailing_of`) is bound both ways and the answer is the UNION of
    the two readings: a candidate either binds is kept. A labelled closure
    (``} b: { }``) binds by its label either way. ``named``: what the
    caller knows of a type name (:func:`takes_closure`).
    """
    if not isinstance(labels, list) or not isinstance(parameters, list) or len(labels) != len(
        parameters,
    ):
        return None
    params = []
    for label, entry in zip(labels, parameters, strict=True):
        if not isinstance(entry, dict) or not (label is None or isinstance(label, str)):
            return None
        params.append(_Param(
            label, bool(entry.get("default")) or bool(entry.get("variadic")),
            bool(entry.get("variadic")),
            takes_closure(entry.get("type"), language, named=named),
        ))
    found: list[Binding] = []
    if trailing == UNSTATED:
        trailing = _stated_trailing(arguments)
    if trailing == UNSTATED:
        maybe = _trailing_of(arguments)
        for each in ((maybe, None) if maybe is not None else (None,)):
            found.extend(b for b in _bound(arguments, params, each) if b not in found)
        return found
    return _bound(arguments, params, trailing)


def _bound(
    arguments: Sequence[Mapping[str, Any]], params: Sequence[_Param], trailing: Optional[int],
) -> list[Binding]:
    """:func:`bindings` for a known trailing closure.

    The unlabelled trailing closure is matched by Swift's forward scan
    (SE-0286): to the next parameter that can take a closure, passing one
    that requires no argument and cannot. With SE-0286's backward-compatible
    rule: a parameter that requires no argument (a default, a variadic) is
    skipped when a later one requires an argument, up to the parameter the
    next trailing closure's label names (``sheet(isPresented: x) { }``
    against ``sheet(isPresented:onDismiss:content:)`` is ``content``'s)."""
    found: list[Binding] = []

    def required_later(j: int, at: int) -> bool:
        follows = arguments[at + 1].get("label") if at + 1 < len(arguments) else None
        for q in params[j + 1:]:
            if follows is not None and q.label == follows:
                return False
            if not q.skippable:
                return True
        return False

    def step(at: int, next_param: int, absorbing: bool, exact: bool, taken: tuple[int, ...]) -> None:
        if at == len(arguments):
            rest = params[next_param + 1 if absorbing else next_param:]
            if all(p.skippable for p in rest):
                found.append(Binding(taken, exact and not rest))
            return
        label = arguments[at].get("label")
        closure = at == trailing
        lambda_ = arguments[at].get("shape") == LAMBDA_SHAPE
        if absorbing and label is None and not closure:
            step(at + 1, next_param, True, exact, (*taken, next_param))
            return
        start = next_param + 1 if absorbing else next_param
        for j in range(start, len(params)):
            p = params[j]
            if closure and p.skippable and required_later(j, at):
                take, passable = False, True
            elif closure:
                take = p.takes_closure is True or (p.takes_closure is None)
                passable = p.skippable and p.takes_closure is not True
                if not take and not passable:
                    return
            else:
                passable = p.skippable and p.label != label
                take = p.label == label and not (lambda_ and p.takes_closure is False)
                if not take and not passable:
                    return
            if take:
                after = j if p.variadic else j + 1
                step(at + 1, after, p.variadic, exact and j == start, (*taken, j))
            if not passable:
                return

    step(0, 0, False, True, ())
    return found


def binds(
    arguments: Sequence[Mapping[str, Any]],
    labels: Any,
    parameters: Any,
    *,
    trailing: Optional[int] = UNSTATED,
    language: str = "swift",
    named: Optional[Named] = None,
) -> Optional[bool]:
    """How the arguments bind a candidate (:func:`bindings`): ``True`` when
    some binding is exact, ``False`` when every one leaves a parameter to its
    default or a variadic one empty, ``None`` when none binds. A candidate
    whose labels and parameters are not recorded one to one is read as
    declaring no parameter."""
    found = bindings(
        arguments, labels, parameters, trailing=trailing, language=language, named=named,
    )
    if found is None:
        found = bindings(arguments, [], [], trailing=trailing, language=language) or []
    if not found:
        return None
    return any(b.exact for b in found)


def bound_types(
    arguments: Sequence[Mapping[str, Any]],
    labels: Any,
    parameters: Any,
    *,
    language: str = "swift",
) -> Optional[frozenset[tuple[Optional[str], ...]]]:
    """The written parameter types the arguments meet, one tuple per way
    they bind the candidate (:func:`bindings`; an ``@autoclosure``'s result,
    a variadic's element); ``None`` when the candidate does not record its
    labels and parameters one to one. Two candidates with the same answer
    take the same arguments at the same types."""
    found = bindings(arguments, labels, parameters, language=language)
    if found is None:
        return None
    return frozenset(
        tuple(_bound_type(parameters[at]) for at in binding.positions) for binding in found
    )


def cannot_bind(
    arguments: Sequence[Mapping[str, Any]],
    labels: Any,
    parameters: Any,
    *,
    language: str = "swift",
) -> bool:
    """A DEFINITE refusal: the candidate records its labels and parameters
    one to one, and no way of binding the arguments to them exists
    (:func:`bindings`). A candidate that records neither (a type, a library
    stand-in) is never refused here."""
    return bindings(arguments, labels, parameters, language=language) == []


def _verdicts_by_label(
    arguments: Sequence[Mapping[str, Any]],
    parameters: Sequence[Any],
    labels: Optional[Sequence[Any]],
    *,
    language: str,
    world: TypeWorld,
    callee: Any,
) -> list[str]:
    """:func:`verdicts` in a language whose arguments bind by label."""
    found = bindings(arguments, list(labels) if labels is not None else None,
                     list(parameters), language=language)
    if found is None:
        return [UNKNOWN] * len(arguments)
    if not found:
        return [MISMATCH] * max(1, len(arguments))
    best: Optional[tuple[tuple[bool, int, bool], list[str]]] = None
    for binding in found:
        judged = [
            fits(argument, _bound_type(parameters[at]), language=language, world=world,
                 callee=callee)
            for argument, at in zip(arguments, binding.positions, strict=True)
        ]
        rank = (MISMATCH not in judged, judged.count(EXACT), binding.exact)
        if best is None or rank > best[0]:
            best = (rank, judged)
    assert best is not None
    return best[1]


def _bound_type(parameter: Any) -> Optional[str]:
    """The type an argument bound to ``parameter`` is judged against (a
    variadic parameter's is written as its element's)."""
    written = parameter.get("type") if isinstance(parameter, dict) else None
    return _argument_side(written if isinstance(written, str) else None)


#: The attribute by which a Swift parameter takes an expression and wraps it
#: in a closure itself (``f(_ s: @autoclosure () -> String)`` called
#: ``f("text")``); swift.py keeps it at the head of the parameter's type.
AUTOCLOSURE: Final[str] = "@autoclosure"


def _argument_side(written: Optional[str]) -> Optional[str]:
    """The type an argument passed to a parameter written ``written`` must
    have: ``written`` itself, but for an ``@autoclosure () -> R`` parameter
    ``R`` (the argument is the expression the compiler wraps, not a
    closure); ``None`` for no type, or an autoclosure whose result the
    spelling does not show."""
    text = (written or "").strip()
    if not text.startswith(AUTOCLOSURE):
        return text or None
    function = text[len(AUTOCLOSURE):].strip()
    arrow = _top_arrow(function)
    return (function[arrow + 2:].strip() or None) if arrow >= 0 else None
