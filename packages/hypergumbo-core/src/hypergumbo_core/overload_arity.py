# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choose among same-named callables by the call's argument count.

THE DEFECT THIS EXISTS FOR. Several analyzers resolve a call by NAME and then
take whatever the name gives them: one symbol (a name-keyed registry keeps the
last one registered), every symbol (Elixir fanned out to each clause of every
arity), or a ``ListNameResolver`` guess among all visible ones (Nim). None of
them looked at how many arguments the call passes, which every one of these
languages uses to pick the callee. So an overload calling its sibling --
``InitKeywords()`` calling ``InitKeywords(is)`` -- was drawn as a call to
itself (WI-hilum, cpp), ``get_timeout()`` inside ``get_timeout/2`` was a
self-loop (WI-rodiz, elixir), and a two-argument ``add`` took a one-parameter
project overload (WI-bivab, nim).

WHERE ARITY IS READ FROM. ``Symbol.meta["parameters"]``, the declared home of
the parameter-arity fact (ADR-0058, :data:`hypergumbo_core.signature_axis.
FACT_HOMES`). It is never parsed back out of ``Symbol.signature``: that string
is a display surface, and the C++ one does not even list a defaulted or a
variadic parameter. A producer builds each entry with :func:`parameter_entry`,
so every language spells "has a default" and "takes any number" the same way.
An entry's ``default`` and ``variadic`` are what :func:`arity_bounds` reads;
``name`` and ``type`` are for readers. Python's entries (``py.py``) predate the
``variadic`` key and spell it ``*args`` in the name; :func:`arity_bounds` reads
that spelling too, so the helper is not wrong about a symbol it was not written
for, though no Python call site consults it.

ABSENT IS NOT EMPTY. A symbol with no ``parameters`` key has an UNKNOWN arity
and is never excluded; ``[]`` is a callable that takes no arguments. Producers
that adopt this helper write the key for every callable, the empty list
included, so the two cannot be confused.

THE CHOICE (:func:`choose_overload`). Candidates arrive in TIERS, nearest
first (cpp: one tier, the definitions of the name in the caller's own file;
nim: the caller's file, its module, then what it imports). The first tier
holding a candidate whose bounds admit the argument count decides:

* one admits: that one, at full confidence;
* several admit: arity cannot decide. The choice says so --
  ``ambiguous=True``, confidence scaled by ``1/sqrt(N)`` exactly as
  ``ListNameResolver`` scales an ambiguous guess, every admitted candidate
  kept -- and names the caller's ``preferred`` candidate when it is among
  them, else the first by position. What the analyzer does with it is its
  own: C++ and Swift read it as a tie, an unresolved call that keeps the
  admitted candidates (ADR-0064 ruling 4; Swift's initializer choice); F#
  and Nim draw the edge to the pick, marked ``resolution_quality="ambiguous"``;
* none admits in any tier: ``symbol=None``; the analyzer decides what that
  means in its language (see each analyzer's call path).

An unknown argument count (a spread, a splice, a macro) admits everything, so
the choice degrades to the pre-arity behaviour rather than inventing a fact.

THE STEP AFTER THE COUNT (:func:`best_by_arguments`). :func:`best_by_arity`
leaves the overloads that take the count with the least help; several there
differ by their parameter TYPES. Where the call states its arguments
(``meta["arguments"]``, :mod:`hypergumbo_core.arguments`), each candidate
is judged argument by argument (:mod:`hypergumbo_core.argument_fit`): one
with a definite mismatch is dropped; of several left, the one EXACT for
every argument is the most specific; anything else is a tie, which a
caller in a language that judges (``argument_fit.judges``) leaves
unresolved with its candidates (ADR-0064 ruling 4). What each type means
reaches the judge from the caller as callables, so this module imports no
linker.

BEFORE AND AROUND THE COUNT. In a language whose table binds by label or
screens members (Swift), a call is screened before any preference
(:func:`screened`; asked by the inherited-calls pass, the
method-call recovery and ``swift.py``'s initializer choice): the candidates
it :func:`reaches` by their modifiers (no ``private`` / ``fileprivate``
member of another file; no type member from a call on a value, nor an
instance member from a call on the type), whose labels its arguments can
bind, for which no argument is a definite ``MISMATCH``, less a
``@_disfavoredOverload`` one another viable overload beats
(:func:`without_disfavoured`; an initializer's screen keeps it). Swift's
preference for the overload needing no default and no variadic holds only
where the facts show it takes the call (:func:`best_by_arity_shown`); else
the others stay beside it as a tie. Overloads differing only in generic
arity are told apart by the type arguments the call writes
(:func:`by_type_arguments`, C#).

THE SAME FACT IS AN IDENTITY INPUT (:func:`declared_arity`,
:func:`declared_arity_stable_id`; WI-tusad). ADR-0035's producer formula hashes
a callable's parameter count and flags beside its name and scope.
``TreeSitterAnalyzer.compute_stable_id`` reads them from a parameter-list node, and in
many grammars there is none under the definition: Elixir and Erlang clauses,
Haskell and OCaml equations, Clojure arity bodies, and the C family, whose
``parameter_list`` sits under the declarator. Those producers either hashed
``param_count 0`` for every overload (the siblings tie, and the per-file split
pass numbers them by emission order) or computed nothing and rode the backstop
floor (two same-name siblings null each other). The parameters were usually
already known: the producer writes them here for overload selection. So the
identity reads the same home, through one helper, instead of each language
growing its own counter.

:func:`declared_arity` reads ``meta["parameters"]`` (the structured list) and
falls back to ``meta["arity"]`` (:data:`ARITY_KEY`), the bare count a producer
records when it knows how many parameters a callable takes but not what they
are -- a BEAM ``@callback`` head, ``name/arity``. ``meta["params"]`` (a name
list) is not read: it cannot say which parameter has a default or takes any
number, and a producer adopting this helper writes :func:`parameter_entry`
records instead. :func:`declared_arity_stable_id` turns the result into the
ADR-0035 formula, anchored to the declaring file the way ``compute_stable_id``
anchors a top-level symbol:

* no parameter declares a type: the untyped tier, ``assemble_stable_id`` with
  the count and the ``ArityFlags`` string. For the same parameters this is the
  value ``compute_stable_id`` would produce had it found the list. A bare count
  has no flags, and its flags slot is empty rather than a claim of "no
  defaults";
* some parameter declares a type (Julia ``f(x::Int)``, GLSL ``vec2 f(vec2)``):
  the typed tier, ``make_typed_stable_id`` over ``(T1,T2)``, a parameter with
  no declared type spelled ``_``, a default marked ``=`` and a variadic ``*``.
  Same-arity overloads that differ only in type need this; the count alone
  ties them.

HOW A LANGUAGE PLUGS IN. (1) Write ``meta["parameters"]`` for every callable
with :func:`parameter_entry`, passing ``type_`` where the grammar declares one
(the empty list for a callable taking none, never an absent key), or
``meta["arity"]`` when only the count is known. (2) Mint ``stable_id`` at
construction with ``declared_arity_stable_id(kind=..., lang=..., path=<repo-
relative path>, name=..., qualified_name=<full scope chain>,
arity=declared_arity(meta), decorators=..., containing_stable_id=<enclosing
scope's id, if the producer threads one>)``. A callable whose arity is unknown
(``declared_arity`` returns None) takes the zero-parameter untyped formula, the
value ``compute_stable_id`` gives it today. ``behaviours.callback_stable_id``
is the first adopter. ``test_stable_id_floor_gate.py`` is how a migration shows: the
language's floor and null counts fall, and its deletion check passes. Replacing
a floor value or a null this way is no scheme bump (ADR-0035 §6); changing a
value the producer already computes (a C-family overload hashed with
``param_count 0``) is a hash-input change §6 governs. A producer that mints
``analyzer.compute_stable_id(node, ...)`` today moves with
:func:`node_declared_arity_stable_id`, which keeps that method's decorators and
its exact value for a callable declaring no arity, so only the ids of
callables with parameters change (C++ definitions, HLSL, Nim, Ada, Pascal,
SQL: the WI-tusad scheme bump).

SYMBOLS MINTED OUTSIDE THE LANGUAGE ANALYZER (:func:`pass_minted_stable_id`;
INV-fufij). The backstop floor runs in ``analyze.all_analyzers`` before the
linkers, and the ``make_synthetic_symbol_identity`` chokepoint stamps only
``language=None`` stand-ins, so a linker that mints a symbol WITH a language
(the gRPC linker's proto ``interface`` per service, the view-template
linker's ``template``) and sets no ``stable_id`` ships it null; a format pass
that runs as an analyzer but is no language's producer (``manifest_targets``:
a ``Package.swift`` target, a Gradle ``mainClass``) rode the floor key. Each
such site mints at construction through this one helper: the ADR-0035
formula of :func:`scoped_stable_id`, its scope chain LED BY THE MINTING PASS
(``owner/scope.../name`` in the qualified-name slot). The pass
is a scope because the language analyzer may emit its own symbol of the same
kind and name in the same file (the proto analyzer's ``interface S`` beside
the gRPC linker's), and the two are different records. ``scope`` carries what
the pass knows of the enclosing scopes (a proto package). Filling a null or a
floor value this way is no scheme bump (ADR-0035 §6).

:func:`scoped_stable_id` is the same formula for a language producer whose
symbols take no parameters but nest (a Dockerfile ``ARG`` in a build stage, a
CSS selector in an ``@media`` rule): the producer passes its scope chain as a
list and the helper joins it with the name, so no producer spells its own
qualified-name format. :func:`nested_qualified_name` is the same chain for a
producer that already hashed an EMPTY qualified name (Bash, Racket, Scheme, V
methods): it spells the chain only for a nested symbol, so adding the chain in
the scheme bump moved only the ids that tied, never a top-level one;
:func:`nested_member_qualified_name` is that rule for a name that already
spells its nearest owner (C++ ``Inner::go``, D ``Inner.go``).

NESTED TABLE KINDS (:func:`scoped_table_stable_id`; INV-fabih). A table kind
(``class``, ``struct``, ``module``, ``type`` ...; ``analyze.base.is_table_kind``)
takes the backstop's table formula ``{kind}:{language}:{path}:{name}``, which
holds no scope: ``class Inner`` nested in class ``A`` and in class ``B`` of one
file share it, the per-file split pass numbers the two by emission order, and
deleting ``A`` moved ``B.Inner``'s id. A producer whose table-kind symbols
nest mints this helper instead: the same formula with ``scope/.../name`` in the
name slot, which is exactly the table value when ``scope`` is empty, so only
nested declarations (the ones that tied) changed in the WI-tusad scheme bump.
Their members do the same in their own formula: a method or field hashes the
FULL owner chain (``A.Inner.go``), not the nearest owner (``Inner.go``), and a
member of a top-level type keeps its value because there the two agree.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Sequence

from .analyze.base import (
    CONTENT_NAME_LANGUAGES, ArityFlags, assemble_stable_id, is_table_kind,
    layout_free, make_declaration_stable_id, make_file_stable_id, make_typed_stable_id,
)
from .argument_fit import EXACT, FITS, MISMATCH, TABLES, UNKNOWN, cannot_bind, shown
from .paths import normalize_path
from .symbol_kinds import runs_on_a_value, runs_on_the_type

if TYPE_CHECKING:
    import tree_sitter

    from .analyze.base import TreeSitterAnalyzer
    from .ir import StableId, Symbol


#: The ``Symbol.meta`` key holding the structured parameter list.
PARAMETERS_KEY = "parameters"

#: The ``Symbol.meta`` key holding a bare parameter count, written where a
#: producer knows how many parameters a callable takes but not what they are
#: (a BEAM ``@callback``; Erlang ``name/arity``).
ARITY_KEY = "arity"


def parameter_entry(
    name: str,
    type_: Optional[str] = None,
    *,
    default: Optional[bool] = False,
    variadic: bool = False,
    declarator: str = "",
    receiver: bool = False,
) -> dict[str, Any]:
    """One element of ``meta["parameters"]``, in the shape every producer shares.

    ``variadic`` is written only when true, so an entry for an ordinary
    parameter is exactly the ``{name, type, default}`` triple ``py.py`` has
    always written. ``declarator`` is the C family's: the marks a parameter's
    declarator adds to ``type`` (``*``, ``&``, ``[3]``, ``(*)(int)``), its name
    removed (``analyze.c_family.c_family_parameter_declarator``); it is kept
    beside ``type``, which readers take as a type NAME, and written only when
    there is one. ``receiver`` (written only when true) marks the parameter
    that is bound to the receiver when the callable is called on one: the
    ``this`` parameter of a C# extension method, which ``x.F(1)`` does not
    write among its arguments and ``Ext.F(x, 1)`` does. ``default=None``
    says the declaration cannot tell: a Kotlin ``override`` may not restate
    the default its parameter takes from the overridden declaration, so a
    call may or may not omit it. Such a parameter is not counted as required
    (``bounds_of_entries``).
    """
    entry: dict[str, Any] = {"name": name, "type": type_, "default": default}
    if variadic:
        entry["variadic"] = True
    if receiver:
        entry["receiver"] = True
    if declarator:
        entry["declarator"] = declarator
    return entry


@dataclass(frozen=True)
class ArityBounds:
    """How many arguments a callable accepts: ``required`` up to ``maximum``.

    ``maximum`` is None when a variadic parameter makes the count unbounded.
    """

    required: int
    maximum: Optional[int]

    def admits(self, arg_count: int) -> bool:
        """True when a call passing ``arg_count`` arguments can bind here."""
        if arg_count < self.required:
            return False
        return self.maximum is None or arg_count <= self.maximum


def bounds_of_entries(
    entries: Sequence[Any], *, on_receiver: bool = False,
) -> Optional[ArityBounds]:
    """Arity bounds of a ``meta["parameters"]`` list; None if it is malformed.
    ``on_receiver``: the call is written on a receiver, which supplies the
    parameter marked ``receiver`` (``parameter_entry``): it is not counted."""
    required = 0
    total = 0
    unbounded = False
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        if on_receiver and entry.get("receiver"):
            continue
        name = entry.get("name")
        if entry.get("variadic") or (
            isinstance(name, str) and name.startswith("*")
        ):
            unbounded = True
            continue
        total += 1
        if entry.get("default", False) is False:
            required += 1
    return ArityBounds(required=required, maximum=None if unbounded else total)


def arity_bounds(symbol: "Symbol", *, on_receiver: bool = False) -> Optional[ArityBounds]:
    """The arity bounds a symbol declares, or None when it declares none.

    None is UNKNOWN, never zero: a symbol whose producer wrote no
    ``parameters`` key may take any number of arguments as far as this
    helper knows.
    """
    entries = (symbol.meta or {}).get(PARAMETERS_KEY)
    if not isinstance(entries, list):
        return None
    return bounds_of_entries(entries, on_receiver=on_receiver)


def narrow_by_arity(
    candidates: Sequence["Symbol"], arg_count: Optional[int], *, on_receiver: bool = False,
) -> list["Symbol"]:
    """The candidates a call with ``arg_count`` arguments can bind to.

    A candidate of unknown arity is kept (it cannot be excluded), and an
    unknown ``arg_count`` keeps every candidate. ``on_receiver``: the call is
    written on a receiver (``bounds_of_entries``).
    """
    if arg_count is None:
        return list(candidates)
    kept: list["Symbol"] = []
    for cand in candidates:
        bounds = arity_bounds(cand, on_receiver=on_receiver)
        if bounds is None or bounds.admits(arg_count):
            kept.append(cand)
    return kept


def declared_around(candidates: Sequence["Symbol"], path: str, line: int) -> Optional[str]:
    """The id of the candidate whose declaration holds ``line`` of ``path``:
    the caller, when a call is written inside one of the overloads it may
    reach (for :func:`best_by_arity`'s ``caller_id``)."""
    for cand in candidates:
        span = cand.span
        if cand.path == path and span is not None and span.start_line <= line <= span.end_line:
            return cand.id
    return None


def best_by_arity(
    candidates: Sequence["Symbol"], arg_count: Optional[int], *, on_receiver: bool = False,
    caller_id: Optional[str] = None,
) -> list["Symbol"]:
    """The candidates a call with ``arg_count`` arguments binds to before the
    types of its arguments are read: of the ones that can take the count
    (:func:`narrow_by_arity`), those that need the least help to take it.

    The order is the one Java (JLS 15.12.2: the phases without variable arity
    before the phase with it), C# (a member applicable in its normal form is
    better than one in its expanded form, and one whose parameters all have
    arguments is better than one that substitutes a default) and Kotlin (a
    non-vararg candidate, and one that uses no default, is more specific)
    share:

    1. every declared parameter gets an argument;
    2. a default is substituted, and no parameter takes "any number";
    3. a variadic parameter takes the rest, or the arity is unknown (such a
       candidate can be neither left out nor preferred).

    The first of these that holds a candidate is returned, in the order
    given. Several in it differ by their parameter TYPES, which nothing here
    reads; ``caller_id`` (the symbol the call is written in) is then left out
    when another remains: among overloads that take the call equally well,
    one calling its own name is delegating to a sibling (``f(String... xs)``
    calling ``f(-1, -1, null, xs)``), and a call to itself is drawn only when
    nothing else can take it. An unknown ``arg_count`` returns every
    candidate.
    """
    if arg_count is None:
        return list(candidates)
    tiers: tuple[list["Symbol"], list["Symbol"], list["Symbol"]] = ([], [], [])
    for cand in candidates:
        bounds = arity_bounds(cand, on_receiver=on_receiver)
        if bounds is None or (bounds.maximum is None and bounds.admits(arg_count)):
            tiers[2].append(cand)
        elif bounds.admits(arg_count):
            tiers[0 if bounds.maximum == arg_count else 1].append(cand)
    best = next((tier for tier in tiers if tier), [])
    return [c for c in best if c.id != caller_id] or best


def best_by_arity_shown(
    candidates: Sequence["Symbol"],
    arg_count: Optional[int],
    arguments: Optional[Sequence[Mapping[str, Any]]],
    judge: "Judge",
    reading: Callable[["Symbol"], Optional[frozenset[Any]]],
    *,
    caller_id: Optional[str] = None,
) -> list["Symbol"]:
    """:func:`best_by_arity` where the count's preference is Swift's RANK
    between overloads the call can both take, not a fact about either.

    Swift prefers the overload needing no default and no variadic only among
    the ones that can take the call. The facts may not show that the
    preferred one can: ``Effect.concatenate(.publisher { })`` states nothing
    about its argument, and ``concatenate(_: some Collection<Self>)`` taking
    the count exactly says nothing of whether an ``Effect`` is a collection
    (it is not: ``concatenate(_: Self...)`` runs). So a candidate the count
    would set aside stays beside the preferred ones (a tie, ADR-0064 rulings
    3 and 4) unless

    * a preferred one is SHOWN to take the call: ``judge`` finds every
      argument ``EXACT`` or ``FITS`` (a closure against a function type; a
      call of no argument), or
    * it takes the stated arguments at the same written parameter types as
      a preferred one (``reading``: the types each binding of the arguments
      meets, ``None`` when not known), so whatever one can take the other
      can, and the rank decides.

    A candidate of unknown arity is set aside as :func:`best_by_arity` sets
    it aside. ``arguments`` ``None`` (nothing stated): :func:`best_by_arity`.
    """
    best = best_by_arity(candidates, arg_count, caller_id=caller_id)
    if arguments is None or arg_count is None:
        return best
    chosen = {c.id for c in best}
    rest = [
        c for c in narrow_by_arity(candidates, arg_count)
        if c.id not in chosen and c.id != caller_id and arity_bounds(c) is not None
    ]
    if not rest or any(
        all(v in _SHOWN for v in shown(arguments, judge(arguments, b))) for b in best
    ):
        return best
    readings = [reading(b) for b in best]
    for c in rest:
        own = reading(c)
        if own is None or own not in readings:
            chosen.add(c.id)
    return [c for c in candidates if c.id in chosen]


#: A C++ type's word, a qualified name whole (``mozilla::dom::Foo``), or one
#: other character.
_TYPE_TOKEN = re.compile(r"(?:::\s*)?[A-Za-z_]\w*(?:\s*::\s*~?[A-Za-z_]\w*)*|\S")
#: Words that say what kind of type follows, not which: ``struct Foo`` is ``Foo``.
_ELABORATING = frozenset({"struct", "class", "enum", "union", "typename"})
_CV = frozenset({"const", "volatile"})


def parameter_types(symbol: "Symbol", *, normalized: bool = False) -> Optional[tuple[str, ...]]:
    """The parameter types ``symbol`` declares (``meta["parameters"]``), each
    its written type and declarator; ``None`` when it records none.

    As written, spacing dropped: two symbols with these equal declare one
    parameter list (a declaration and its definition). ``normalized``
    also drops what certainly does not change the type a parameter has in the
    function's signature, so an override written in another file compares
    equal to the method it overrides: a qualifier before a name
    (``mozilla::dom::Foo*`` is ``Foo*``), ``struct`` / ``class`` / ``enum`` /
    ``typename``, and a top-level ``const`` / ``volatile`` (``const int`` is
    ``int``, ``Foo* const`` is ``Foo*``; the ``const`` of ``const Foo&`` stays).
    Parameter names and default arguments are never part of it. A typedef is
    not seen through.
    """
    parameters = (symbol.meta or {}).get(PARAMETERS_KEY)
    if not isinstance(parameters, list):
        return None
    written = [
        f"{p.get('type') or ''} {p.get('declarator') or ''}"
        for p in parameters if isinstance(p, dict)
    ]
    if not normalized:
        return tuple("".join(w.split()) for w in written)
    return tuple(_normalized_type(w) for w in written)


def _normalized_type(written: str) -> str:
    """``written`` as :func:`parameter_types` normalizes it."""
    tokens = [t for t in _TYPE_TOKEN.findall(written) if t not in _ELABORATING]
    depth, top = 0, []
    for i, token in enumerate(tokens):
        if token in "<([":
            depth += 1
        elif token in ">)]":
            depth -= 1
        elif depth == 0:
            top.append(i)
    marks = [i for i in top if tokens[i] in ("*", "&", "&&")]
    if not marks:
        dropped = {i for i in top if tokens[i] in _CV}
    else:
        dropped = {i for i in top if i > marks[-1] and tokens[i] in _CV}
    words = [
        re.sub(r"\s", "", t).rsplit("::", 1)[-1] if t[0].isalpha() or t[0] in "_:" else t
        for i, t in enumerate(tokens) if i not in dropped
    ]
    out = ""
    for word in words:
        if out and (out[-1].isalnum() or out[-1] == "_") and (word[0].isalnum() or word[0] == "_"):
            out += " "
        out += word
    return out


def written_type_arguments(meta: Optional[Mapping[str, Any]]) -> Optional[int]:
    """How many explicit type arguments a stub's call writes
    (``meta["type_argument_count"]``), or ``None`` when it does not say (no
    key, or sites of one stub that wrote different counts)."""
    written = (meta or {}).get("type_argument_count")
    return written if isinstance(written, int) and not isinstance(written, bool) else None


def by_type_arguments(
    candidates: Sequence["Symbol"], written: Optional[int],
) -> list["Symbol"]:
    """Of overloads the argument count leaves (:func:`best_by_arity`), the
    ones a call writing ``written`` explicit type arguments can call
    (WI-tosut part b): those whose ``meta["type_arity"]``, the type
    parameters the method itself declares, is ``written``.

    Overloads that differ only in their generic arity (C# ``Handle()`` and
    ``Handle<TException>()``; ``Execute(Action)`` and
    ``Execute<TResult>(Func<TResult>)``) take the arguments alike, and no
    argument type tells them apart; the written type arguments do, and
    definitely: C# has no partial type-argument list. A call that writes
    none (``written`` 0) drops nothing, its type arguments being inferred;
    ``written`` ``None`` (the stub does not say) drops nothing. A candidate
    that does not say how many it declares is kept (absent is not zero).
    When no candidate declares ``written`` the facts disagree somewhere (the
    method meant is an ancestor's or an extension): every one is kept, as
    ``best_by_arguments`` keeps all on a mismatch of every one."""
    if not written:
        return list(candidates)
    kept = [
        c for c in candidates
        if not isinstance((c.meta or {}).get("type_arity"), int)
        or (c.meta or {})["type_arity"] == written
    ]
    return kept or list(candidates)


#: The modifiers that keep a member in its own file.
_FILE_PRIVATE_WORDS = frozenset({"private", "fileprivate"})


def reaches(
    candidate: "Symbol", *, language: str, on_type: Optional[bool], caller_path: str,
) -> bool:
    """Whether a call can reach ``candidate`` by its modifiers alone, in a
    language whose table screens members (``argument_fit``'s
    ``screens_members``: Swift); ``True`` in every other language.

    * A ``private`` or ``fileprivate`` member (its modifiers, or a canonical
      ``visibility`` of ``private``) declared in another file than the
      caller's: no.
    * A METHOD, when the call says what it is written on (``on_type``):
      the language's statement of what a call on the type and a call on a
      value may run (``symbol_kinds.runs_on_the_type`` /
      ``runs_on_a_value``, Swift: type members and instance members), read
      from the one reader of the fact (``symbol_kinds.takes_no_receiver``).
      ``None`` (a bare call, ``self.m()``): not read. An initializer or any
      other kind is not judged by this rule.

    Definite only: what the symbol records. An overload's preference
    (``@_disfavoredOverload``) is not reachability: :func:`without_disfavoured`."""
    table = TABLES.get(language)
    if table is None or not table.screens_members:
        return True
    modifiers = set(candidate.modifiers or ())
    if (modifiers & _FILE_PRIVATE_WORDS or candidate.visibility == "private") and (
        candidate.path != caller_path
    ):
        return False
    if candidate.kind == "method" and on_type is not None:
        runs = runs_on_the_type if on_type else runs_on_a_value
        return runs(language, candidate.meta)
    return True


#: The Swift attribute by which an overload loses to any other that can take
#: the call (``meta["decorators"]``, as the Swift analyzer writes it).
DISFAVOURED = "_disfavoredOverload"


def disfavoured(candidate: "Symbol") -> bool:
    """Does ``candidate`` carry ``@_disfavoredOverload`` among its recorded
    ``meta["decorators"]``."""
    decorators = (candidate.meta or {}).get("decorators")
    return isinstance(decorators, list) and any(
        isinstance(d, dict) and d.get("name") == DISFAVOURED for d in decorators
    )


def without_disfavoured(
    candidates: Sequence["Symbol"],
    arguments: Sequence[Mapping[str, Any]],
    judge: "Judge",
    caller_id: Optional[str] = None,
) -> list["Symbol"]:
    """``candidates`` without each disfavoured one that another, not
    disfavoured, beats; else all of them.

    WI-hinos. The attribute is a ranking the declaration states: a
    ``@_disfavoredOverload`` declaration loses to any other VIABLE overload,
    whatever else would prefer it (needing no default argument, as NIO's
    ``executeThenClose`` without ``isolation:`` does). It is not a mismatch:
    the only overload left is chosen. Read after the labels have screened
    the candidates and before the count's preference among them, so it
    outranks that preference as Swift's ranking does.

    Viable as far as the facts tell: the other takes the call's argument
    count (:func:`narrow_by_arity`) and ``judge`` finds no argument a
    ``MISMATCH`` for it, nor ``UNKNOWN`` where the disfavoured one's verdict
    is known. So TCA's ``store.send(.case)`` runs ``send(_: Action)``, not
    the disfavoured ``send(_: CaseKeyPath<Action, Void>)``: no stated fact
    shows the plain one cannot take ``.case``. Where the other's fit is
    unknown and the disfavoured one's is not (Alamofire's two-parameter
    closure against a one-parameter ``(HTTPURLResponse) -> Void``, which only
    a tuple could take; TCA's ``store.send(\\.path)``, a key-path literal
    being a known fit for ``CaseKeyPath<Action, Void>`` and unknown for
    ``Action``), the attribute decides nothing and the later steps judge
    both. The other's verdicts are read through ``argument_fit.shown``: a
    key-path literal's fit is read from a type's name and keeps a candidate
    in, never sets one aside. A candidate the judge finds a definite
    ``MISMATCH`` for an argument (Swift: a closure against a builtin value
    type, an array, a tuple, ``some P`` / ``any P``) sets nothing aside, and
    the disfavoured one is chosen.

    ``caller_id`` (the symbol the call is written in) sets nothing aside:
    :func:`best_by_arity` leaves it out when another remains, so a call to a
    disfavoured overload of the caller's own name (TCA's ``presentation``)
    keeps that overload.

    The rule's stated limit: a favoured overload that cannot take the call
    for a reason no fact shows still wins. ``f.put("hello")`` beside
    ``put(_: Int)`` and a disfavoured ``put(_: String)`` binds
    ``put(_: Int)``: the literal's type is not stated, so ``put(Int)``'s fit
    is ``UNKNOWN`` like the other's, and the attribute decides."""
    count = len(arguments)
    plain = [
        shown(arguments, judge(arguments, c)) for c in narrow_by_arity(candidates, count)
        if not disfavoured(c) and c.id != caller_id
    ]
    if not plain:
        return list(candidates)

    def beaten(candidate: "Symbol") -> bool:
        if not disfavoured(candidate):
            return False
        own = list(judge(arguments, candidate))
        return any(
            all(
                theirs != MISMATCH and (theirs != UNKNOWN or mine == UNKNOWN)
                for theirs, mine in zip(other, own, strict=True)
            )
            for other in plain
        )

    return [c for c in candidates if not beaten(c)]


def screened(
    candidates: Sequence["Symbol"],
    arguments: Sequence[Mapping[str, Any]],
    judge: "Judge",
    *,
    language: str,
    on_type: Optional[bool],
    caller_path: str,
    caller_id: Optional[str] = None,
    disfavour: bool = True,
) -> list["Symbol"]:
    """The candidates a call can run before any preference among them, in a
    language whose table binds arguments by label or screens members
    (Swift): those the call :func:`reaches`, whose labels the arguments can
    bind (``argument_fit.cannot_bind``), for which no argument is a definite
    ``MISMATCH``, without a disfavoured one another sets aside
    (:func:`without_disfavoured`) unless ``disfavour`` is false.

    An INITIALIZER's screen passes ``disfavour=False``: where the argument
    types are not known, ``@_disfavoredOverload`` is the type checker's
    tie-break among overloads it has typed, not a fact about which
    initializer a construction or a delegating ``self.init`` runs, so it
    leaves the candidates a tie (TCA's ``Deprecations.swift`` delegations).
    A method call keeps the rule.

    One screen, asked by the inherited-calls pass before its count and by
    the method-call recovery before it binds a hinted class's overload: a
    call whose labels no overload binds (``Req().validate(status: 200)``
    beside ``validate(_:)`` overloads) is bound by neither."""
    table = TABLES.get(language)
    by_label = table is not None and table.binds_by_label
    left = [
        c for c in candidates
        if reaches(c, language=language, on_type=on_type, caller_path=caller_path)
        and not (by_label and cannot_bind(
            arguments, (c.meta or {}).get("arg_labels"), (c.meta or {}).get(PARAMETERS_KEY),
            language=language,
        ))
        and MISMATCH not in judge(arguments, c)
    ]
    return without_disfavoured(left, arguments, judge, caller_id) if disfavour else left


#: The verdicts that show an argument fits its parameter.
_SHOWN = frozenset({EXACT, FITS})


#: The verdicts for one candidate: one per argument, as
#: ``argument_fit.verdicts`` answers them.
Judge = Callable[[Sequence[Mapping[str, Any]], "Symbol"], Sequence[str]]


def best_by_arguments(
    candidates: Sequence["Symbol"],
    arguments: Optional[Sequence[Mapping[str, Any]]],
    judge: Judge,
    *,
    typed_origins: Optional[Callable[[Mapping[str, Any]], Optional[dict[str, Any]]]] = None,
) -> list["Symbol"]:
    """The step after :func:`best_by_arity`: of its candidates, the ones the
    call's stated arguments (``meta["arguments"]``,
    :mod:`hypergumbo_core.arguments`) leave. One is the callee; two or more
    are a TIE, which the caller leaves unresolved where its language judges
    (``argument_fit.judges``; ADR-0064 ruling 4).

    1. Drop every candidate for which some argument is a ``MISMATCH``.
    2. One left: it.
    3. Several left: the one, if exactly one, that is ``EXACT`` for EVERY
       argument (so every argument stated a type); the others need a
       conversion or are not known to fit, and it is the most specific.
    4. Otherwise the ones left, in the order given: a tie.

    Step 1 dropping every candidate means a fact is wrong somewhere: all
    are kept, a tie. ``arguments`` ``None`` (nothing stated, or sites that
    stated different lists) or fewer than two candidates: unchanged.

    ``typed_origins``: for an argument stated by where it came from
    (``origin``), the entry to judge instead, as the pass types a receiver's
    origin; ``None`` when it types nothing. Asked only when the stated
    types leave a tie: it resolves a call per argument, so it is LAZY.
    """
    if arguments is None or len(candidates) < 2:
        return list(candidates)
    left = _decided_by(candidates, arguments, judge)
    if len(left) > 1 and typed_origins is not None and any("origin" in a for a in arguments):
        typed = [
            (typed_origins(a["origin"]) or a) if "origin" in a else a for a in arguments
        ]
        left = _decided_by(candidates, typed, judge)
    return left


def _decided_by(
    candidates: Sequence["Symbol"], arguments: Sequence[Mapping[str, Any]], judge: Judge,
) -> list["Symbol"]:
    """Steps 1 to 4 of :func:`best_by_arguments` over one argument list."""
    judged = [(c, list(judge(arguments, c))) for c in candidates]
    left = [(c, v) for c, v in judged if MISMATCH not in v] or judged
    if len(left) == 1:
        return [left[0][0]]
    exact = [c for c, v in left if arguments and all(verdict == EXACT for verdict in v)]
    return exact if len(exact) == 1 else [c for c, _ in left]


@dataclass(frozen=True)
class OverloadChoice:
    """The outcome of :func:`choose_overload`.

    ``symbol`` is None when no candidate in any tier admits the call.
    ``admitted`` is the set the choice was made from; ``ambiguous`` is True
    when it held more than one, in which case ``confidence`` is
    ``1/sqrt(len(admitted))`` and ``symbol`` is one of them, not THE callee.
    """

    symbol: Optional["Symbol"]
    confidence: float
    ambiguous: bool
    admitted: tuple["Symbol", ...]


def _position_key(sym: "Symbol") -> tuple[str, int, int]:
    span = sym.span
    return (
        sym.path,
        span.start_line if span is not None else 0,
        span.start_col if span is not None else 0,
    )


def choose_overload(
    tiers: Sequence[Sequence["Symbol"]],
    arg_count: Optional[int],
    *,
    preferred: Optional["Symbol"] = None,
) -> OverloadChoice:
    """Pick the callee among same-named candidates; see the module docstring."""
    for tier in tiers:
        admitted = narrow_by_arity(tier, arg_count)
        if not admitted:
            continue
        if len(admitted) == 1:
            return OverloadChoice(admitted[0], 1.0, False, (admitted[0],))
        ordered = sorted(admitted, key=_position_key)
        pick = preferred if preferred is not None and any(
            c is preferred for c in ordered
        ) else ordered[0]
        return OverloadChoice(
            pick, 1.0 / math.sqrt(len(ordered)), True, tuple(ordered),
        )
    return OverloadChoice(None, 0.0, False, ())


@dataclass(frozen=True)
class DeclaredArity:
    """What a callable's declaration says about its parameters, as identity input.

    ``flags`` is the ``ArityFlags`` string (``"False,False,False"``) when the
    parameters are known, and ``""`` for a bare count, whose defaults and
    variadics were never observed. ``types`` is the per-parameter type
    spelling, empty unless some parameter declares one.
    """

    param_count: int
    flags: str
    types: tuple[str, ...] = ()

    @property
    def type_signature(self) -> str:
        """``(T1,T2)`` for the typed tier, or ``""`` when no type is declared."""
        return f"({','.join(self.types)})" if self.types else ""


def declared_arity_of_entries(entries: Sequence[Any]) -> Optional[DeclaredArity]:
    """:class:`DeclaredArity` of a ``meta["parameters"]`` list; None if malformed.

    Variadic and default are read the way :func:`bounds_of_entries` reads them,
    including Python's ``*args`` / ``**kwargs`` spelling (``**`` is the
    keyword variadic). A C-family entry's ``declarator`` marks are spelled
    after its type (``int*``, ``int(*)(int)``; WI-pohom-turot), so
    ``f(int)`` / ``f(int*)`` hash apart.
    """
    has_defaults = has_varargs = has_kwargs = False
    spelled: list[str] = []
    typed = False
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        name = entry.get("name")
        star = isinstance(name, str) and name.startswith("*")
        kwargs = isinstance(name, str) and name.startswith("**")
        variadic = bool(entry.get("variadic")) or (star and not kwargs)
        default = bool(entry.get("default"))
        has_kwargs = has_kwargs or kwargs
        has_varargs = has_varargs or variadic
        has_defaults = has_defaults or default
        type_ = entry.get("type")
        declarator = entry.get("declarator")
        typed = typed or bool(type_) or bool(declarator)
        mark = "*" if variadic or kwargs else ""
        written = layout_free(f"{type_ or '_'} {declarator}") if declarator else type_ or "_"
        spelled.append(f"{mark}{written}{'=' if default else ''}")
    flags = ArityFlags(
        param_count=len(spelled),
        has_defaults=has_defaults,
        has_varargs=has_varargs,
        has_kwargs=has_kwargs,
    )
    return DeclaredArity(
        len(spelled), flags.as_flags_str(), tuple(spelled) if typed else (),
    )


def declared_arity(meta: Optional[Mapping[str, Any]]) -> Optional[DeclaredArity]:
    """The arity a callable's ``meta`` declares, or None when it declares none.

    ``meta["parameters"]`` wins; a bare ``meta["arity"]`` count is the
    fallback. None is UNKNOWN, as for :func:`arity_bounds`.
    """
    if not meta:
        return None
    entries = meta.get(PARAMETERS_KEY)
    if isinstance(entries, list):
        return declared_arity_of_entries(entries)
    count = meta.get(ARITY_KEY)
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        return DeclaredArity(count, "")
    return None


def declared_arity_stable_id(
    *,
    kind: str,
    lang: str,
    path: str,
    name: str,
    qualified_name: str,
    arity: Optional[DeclaredArity],
    decorators: str = "",
    containing_stable_id: str = "",
    result_type: str = "",
) -> StableId:
    """The ADR-0035 producer stable_id of a callable whose arity came from meta.

    See the module docstring for the tier choice. ``path`` must be
    repo-relative (it is folded in as the file anchor when
    ``containing_stable_id`` is empty, as ``compute_stable_id`` does), and
    ``decorators`` is the sorted, comma-joined modifier list.

    ``result_type`` is for a language whose overload profile includes the
    result (Ada: ``function F return Integer`` / ``function F return Float``
    take no parameter and differ only there). A non-empty one takes the typed
    tier over ``(T1,...)->R``, a parameter with no declared type spelled
    ``_``; an empty one leaves the value as above.
    """
    file_anchor = make_file_stable_id(lang, normalize_path(path))
    containing = containing_stable_id or file_anchor
    if result_type:
        params = (
            arity.types if arity is not None and arity.types
            else ("_",) * (arity.param_count if arity is not None else 0)
        )
        return make_typed_stable_id(
            kind, f"({','.join(params)})->{result_type}", "", containing_stable_id,
            decorators, name=name, qualified_name=qualified_name,
            file_stable_id=file_anchor,
        )
    if arity is not None and arity.types:
        return make_typed_stable_id(
            kind, arity.type_signature, "", containing_stable_id, decorators,
            name=name, qualified_name=qualified_name, file_stable_id=file_anchor,
        )
    if arity is None:
        arity = DeclaredArity(0, ArityFlags(0, False, False, False).as_flags_str())
    return assemble_stable_id(
        kind, arity.param_count, arity.flags, decorators, containing,
        name, qualified_name, names_are_content=lang in CONTENT_NAME_LANGUAGES,
    )


#: Joins a scope chain and the symbol's name in the qualified-name slot
#: :func:`scoped_stable_id` hashes.
SCOPE_SEPARATOR = "/"


def nested_qualified_name(scope: Sequence[str], name: str) -> str:
    """The qualified-name slot for a producer that hashed an EMPTY one.

    Several producers mint ``compute_stable_id`` with no qualified name (Bash,
    Racket, Scheme, V), so two same-name symbols in different scopes of one
    file (``run`` nested in two Bash functions, ``run`` in two Racket
    submodules) tie and the per-file split pass orders them by emission. This
    returns ``scope[0]/.../scope[-1]/name`` for a nested symbol and ``""`` for
    a top-level one, so the scheme bump that adds the chain changes only the
    ids that tied: a top-level symbol keeps the value it had. (A producer
    adopting a chain from scratch uses :func:`scoped_stable_id`, which spells
    the top-level name too.)
    """
    return SCOPE_SEPARATOR.join((*scope, name)) if scope else ""



def nested_member_qualified_name(
    scope: Sequence[str], name: str, separator: str,
) -> str:
    """:func:`nested_qualified_name` for a name that already spells its nearest
    owners (``Inner::go``, ``Inner.go``; INV-fabih).

    Producers that hashed an EMPTY qualified name beside such a name (C++, D)
    tied two nested ``class Inner`` and their members. ``scope`` is the full
    chain of enclosing scopes; the trailing ones ``name`` already spells
    (split on ``separator``) are dropped, and what is left goes through
    :func:`nested_qualified_name`: ``""`` for a top-level declaration and a
    member of a top-level type, ``A/Inner::go`` for a member of a nested one.
    """
    spelled = name.split(separator)[:-1]
    if spelled and list(scope[-len(spelled):]) == spelled:
        scope = scope[:-len(spelled)]
    return nested_qualified_name(scope, name)


def scoped_stable_id(
    *,
    kind: str,
    lang: str,
    path: str,
    name: str,
    scope: Sequence[str] = (),
    arity: Optional[DeclaredArity] = None,
    decorators: str = "",
) -> StableId:
    """The ADR-0035 producer stable_id of a declaration whose scope chain the
    producer holds as a list: :func:`declared_arity_stable_id` with the
    qualified name ``scope[0]/.../scope[-1]/name``.

    For the producers whose symbols have no parameter list (a Dockerfile
    ``ARG``, a CSS selector, a Makefile target, a TOML table) ``arity`` stays
    None; ``scope`` is what the grammar nests the symbol in (the build stage,
    the ``@media`` query and rule, the conditional branch). Two symbols that
    are still identical after that are a same-scope tie, which the per-file
    split pass orders (ADR-0035 §1). ``path`` must be repo-relative.
    """
    return declared_arity_stable_id(
        kind=kind, lang=lang, path=path, name=name,
        qualified_name=SCOPE_SEPARATOR.join((*scope, name)), arity=arity,
        decorators=decorators,
    )


#: Table kinds whose formula is not ``{kind}:{language}:{path}:{name}``: a file
#: hashes its path alone, a project its name alone. Neither nests.
_UNSCOPED_TABLE_KINDS = frozenset({"file", "project"})


def scoped_table_stable_id(
    *,
    kind: str,
    lang: str,
    path: str,
    name: str,
    scope: Sequence[str] = (),
) -> StableId:
    """The table-formula stable_id of a table-kind declaration nested in
    ``scope`` (INV-fabih; see the module docstring).

    ``make_declaration_stable_id(kind, lang, path, "scope[0]/.../name")``: the
    backstop's own value for a top-level declaration (empty ``scope``), the
    scope chain in the name slot for a nested one. ``path`` must be
    repo-relative. Raises ``ValueError`` for a kind the backstop has no
    ``{kind}:{language}:{path}:{name}`` table formula for.
    """
    if not is_table_kind(kind) or kind in _UNSCOPED_TABLE_KINDS:
        raise ValueError(f"{kind!r} has no scoped table formula")
    return make_declaration_stable_id(
        kind, lang, normalize_path(path), SCOPE_SEPARATOR.join((*scope, name)),
    )


def pass_minted_stable_id(
    *,
    owner: str,
    kind: str,
    lang: str,
    path: str,
    name: str,
    scope: Sequence[str] = (),
    arity: Optional[DeclaredArity] = None,
) -> StableId:
    """The ADR-0035 producer stable_id of a symbol a pass outside the language
    analyzer mints (INV-fufij; see the module docstring): :func:`scoped_stable_id`
    with the minting pass as the outermost scope.

    ``owner`` is the minting pass's id (``make_pass_id`` name, which carries no
    version, so a pass upgrade moves no id); ``path`` must be repo-relative.
    """
    return scoped_stable_id(
        kind=kind, lang=lang, path=path, name=name, scope=(owner, *scope),
        arity=arity,
    )


def node_declared_arity_stable_id(
    analyzer: "TreeSitterAnalyzer",
    node: "tree_sitter.Node",
    *,
    kind: str,
    name: str,
    meta: Optional[Mapping[str, Any]],
    file_stable_id: str,
    qualified_name: str = "",
    result_type: str = "",
    qualifiers: Sequence[str] = (),
) -> StableId:
    """``compute_stable_id`` with the arity read from ``meta`` instead of the node.

    For a producer that already mints ``analyzer.compute_stable_id(node, ...)``
    and whose grammar puts no parameter-list node where that method looks
    (the C family's declarator, Nim, Ada, Pascal, SQL), so every overload
    hashed ``param_count 0`` and the siblings tied. The decorators are the
    ones ``compute_stable_id`` reads from the node, and a callable whose
    ``meta`` declares no arity gets exactly ``compute_stable_id``'s value, so
    only the ids of callables WITH parameters change: the scheme-bump scope.
    ``result_type`` is passed through to :func:`declared_arity_stable_id`
    (Ada functions). ``qualifiers`` are words the producer read that make
    the callable another one and that ``_extract_decorator_names`` does not
    see (a C++ member's ``const`` / ``volatile`` / ``&`` / ``&&``,
    ``analyze.c_family.c_family_function_qualifiers``; WI-pohom-turot): they
    join the decorators, sorted, so a callable with none keeps its value.
    """
    arity = declared_arity(meta)
    if arity is None and not qualifiers:
        return analyzer.compute_stable_id(
            node, kind=kind, name=name, qualified_name=qualified_name,
            file_stable_id=file_stable_id,
        )
    decorators = ",".join(sorted([*analyzer._extract_decorator_names(node), *qualifiers]))
    return declared_arity_stable_id(
        kind=kind, lang=analyzer.lang, path="", name=name,
        qualified_name=qualified_name, arity=arity, decorators=decorators,
        containing_stable_id=file_stable_id, result_type=result_type,
    )
