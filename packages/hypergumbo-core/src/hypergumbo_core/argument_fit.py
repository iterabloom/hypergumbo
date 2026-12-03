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
      CLASS (not an interface);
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
per language: the builtin names, the primitives (which no null reaches),
the top types, the implicit conversions between builtins, the names that
are arrays, how a variadic parameter's type is written, and the flag for
user-defined conversions. A language with no table is judged by the
default: ``EXACT`` when both name the same repository declaration, else
``UNKNOWN``, so nothing is ever dropped in it.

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
    depth = 0
    for i, ch in enumerate(text):
        if ch in "(<[":
            depth += 1
        elif ch in ")>]" and not (ch == ">" and text[i - 1:i] == "-"):
            depth -= 1
        elif ch == "-" and text[i + 1:i + 2] == ">" and depth == 0:
            return True
    return False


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
    if shape == "null":
        return (
            MISMATCH if parameter.kind == _BUILTIN and parameter.name in table.primitives
            and not parameter.nullable else UNKNOWN
        )
    if shape == "lambda":
        if parameter.kind == _FUNCTION:
            return EXACT  # a lambda's own type is a function type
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
) -> list[str]:
    """One verdict per argument against a candidate's ``parameters``."""
    judged: list[str] = []
    for argument, types in zip(arguments, parameter_types(
        arguments, parameters, language=language, on_receiver=on_receiver,
    ), strict=True):
        judged.append(max(
            (fits(argument, t, language=language, world=world, callee=callee) for t in types),
            key=_RANK.__getitem__, default=UNKNOWN,
        ))
    return judged
