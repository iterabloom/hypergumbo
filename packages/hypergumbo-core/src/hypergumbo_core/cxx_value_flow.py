# SPDX-License-Identifier: AGPL-3.0-or-later
"""Value flow inside C++ functions: a read's OUT-ARGUMENT to a dangerous use.

``verify-claims --taint-overlay NAME`` asks whether a value read from another
process becomes the length of a raw copy, the size of an allocation, the index
of a raw array or an operand of pointer arithmetic with nothing bounding it on
the way. Call-graph reachability cannot answer that: it says only that one
function calls both a read and a copy, and reports a copy that runs before the
read. WHICH calls read, copy, allocate and check is data, one file per code
base under ``taint_value_flow/``; nothing here names a project's function.

WHY NOT THE ADR-0017 WALK. C++ bodies parse into nearly C's nodes and C's
def/use extractor runs on them, but :func:`taint.propagate_taint_ddg` is built
on facts this question does not have or needs more of:

* ``Get(reader, &len)`` defines ``len``. The C extractor records a use of it
  and no definition, so the walk never starts (C has the same gap for
  ``read(fd, buf, n)``).
* a use on the sink's LINE counts as reaching it. Here the argument position is
  the point: ``memcpy(&len, src, 4)`` is not a copy of length ``len``.
* nothing there knows what a check is.
* registering C++ there would change every claim on every C++ repository.

How It Works
------------
One structured walk per function body, over the syntax tree. The state maps a
MEMORY PATH (``len``, ``out*.size``) to the reads whose value it holds. An
assignment moves the set, arithmetic unions it, a branch splits the state and
the arms join. A condition is evaluated for BOTH outcomes (``&&``, ``||`` and
``!`` included), and on the outcome where a comparison bounds a value from
above that read is dropped from every path at once, so a check of ``total``
also clears the ``len`` it was computed from.

WHAT COUNTS AS A CHECK, deliberately wide, because a wrong report costs more
than a missing one: an upper-bounding or equality comparison on the surviving
branch, with any other operand; a predicate the value is passed to
(``IsSane(v)``) on both branches; a callee that bounds its parameter on every
way back, or takes it by a reference that is not const; an assertion the
rows say is kept in release builds; ``%`` and ``&`` by a trusted operand;
``min``; a ``switch`` on it; an overflow-checked integer type of the rows. NOT a
check: the read's own success test, ``v != 0``, an assertion absent from
release builds, and ``i < count`` for ``count``.

WHAT IS NEVER REPORTED however unchecked: a value not DECLARED as an integer
(a struct's field, an enum class: their deserializer may validate them, in code
the walk does not read), and one whose type is too narrow to matter (an
allocation sized by a ``uint16_t``, a ``uint8_t`` into an array of 256).

A value handed to a call that sizes storage (``buf.resize(len)``) is still
unchecked, but the buffer used next may be exactly that long, so from there on
only an allocation is reported, not a copy, an index or pointer arithmetic.

CALLEES. A value passed as an argument is followed into the callee's parameter
when the map resolved that call, up to :data:`MAX_DEPTH` calls.

WHAT IT DOES NOT SEE, and then says nothing: a value stored in a member or
returned and used by another function, a loop bounded by the value that indexes
with its counter, an alias made through a reference, a signed value that is
negative after ``v < max``, a narrow value made wide again by arithmetic it went
through in another statement. A function with a parse error or a ``goto``, or past
:data:`MAX_WORK`, is listed as not walked.

A REMOVAL NEEDS PROOF. The walk may remove a call-graph flow (:func:`arbitrate`)
only where it saw that no value of the read gets to the call. What it does not
follow counts as getting there: an object one of whose parts holds the read
(``Run(&req)`` after ``ReadParam(r, &req.cmd)``), anything handed to a call that
was not followed or that keeps it (a container, a holder: every later call may
hand it on), any call inside a lambda, and a sink handed a value not declared
an integer. Those flows stay, and the value's leaving is an escape. A store
leaves too unless only this function can name the memory: a global, a static
or a member of ``this``, through a pointer or reference, and a local whose
address (or the local itself, for a reference parameter, or as ``this``) a
call was handed or a lambda captured by reference (:attr:`_State.shared`): a
later call, or another function, may read it there. So does a
call with a read's method name on a receiver whose type the walk cannot tell
(a member, ``auto``; a ``typedef`` or ``using`` of the file or class is looked
through): it may be a read, so it is listed as one not followed. Two sources
of a WRONG report are known: two branches on the same condition are joined in
between, so a check under the first ``if (has)`` does not count under the
second; and a check only one side of an ``#if`` makes does not count, whichever
side a release builds.
"""
from __future__ import annotations

import dataclasses
import functools
import re
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NamedTuple, Optional

from .yaml_catalogs import read_catalogue_yaml

if TYPE_CHECKING:
    from .taint import TaintFlowFinding, TaintSource, UnfollowedEscape

_VALUE_FLOW_DIR = Path(__file__).parent / "taint_value_flow"

#: How many calls a value is followed through.
MAX_DEPTH = 3

#: How many parsed files are kept at once. A tree costs about 40 bytes per
#: source byte, so a repository's worth is gigabytes; the walk goes file by
#: file and its callees are few files, so the last few parses are the ones it
#: comes back to, and any other is parsed again.
MAX_FILES = 16

#: A loop body is walked until its entry state stops growing. Origins only
#: accumulate at a join, so this bound is a guard, not a tuning knob.
_MAX_LOOP_PASSES = 8

_INTEGRAL = re.compile(
    r"^(?:(?:unsigned|signed|long|short|int|char|const|volatile|constexpr)\s*)+$"
    r"|^(?:const\s+)?(?:std::)?(?:u?int(?:8|16|32|64|ptr|max)_t|s?size_t|ptrdiff_t|off_t"
    r"|char(?:8|16|32)_t)(?:\s+const)?$"
)
#: Unsigned types whose every value is small. A signed one is not here: a
#: negative value converts to a huge size.
_NARROW = {
    "uint8_t": 0xFF, "unsigned char": 0xFF, "char8_t": 0xFF,
    "uint16_t": 0xFFFF, "unsigned short": 0xFFFF, "char16_t": 0xFFFF,
}
#: Bytes per element, for a byte length against an array's declared extent.
_WIDTHS = {
    "char": 1, "signed char": 1, "unsigned char": 1, "uint8_t": 1, "int8_t": 1, "bool": 1,
    "char16_t": 2, "uint16_t": 2, "int16_t": 2, "short": 2, "uint32_t": 4, "int32_t": 4,
    "int": 4, "unsigned int": 4, "float": 4, "uint64_t": 8, "int64_t": 8, "size_t": 8,
    "double": 8,
}
#: What one function may cost, in nodes visited plus paths touched; past it the
#: function is listed as not walked. Counted, not timed, so a run repeats.
MAX_WORK = 5_000_000

_COMPARISONS = frozenset({"<", "<=", ">", ">=", "==", "!="})
#: Standard names; a rows file adds its code base's own.
_FLAGS = frozenset({"bool", "float", "double"})
_CASTS = frozenset({"static_cast", "reinterpret_cast", "const_cast", "dynamic_cast",
                    "bit_cast", "move", "forward"})
#: Accessors of the optional or result a read returned.
_UNWRAPS = frozenset({"value", "get"})
#: Operators whose result is bounded when the OTHER operand is trusted.
_MASKS = frozenset({"%", "&"})


class Origin(NamedTuple):
    """One read (or one parameter, when a callee is asked about itself)."""

    byte: int
    line: int
    text: str
    callee: str
    #: Declared as an integer. A struct's field, an enum class and an unknown
    #: typedef are not: their deserializer may have validated them, in code
    #: this walk does not read, so no use of them is reported.
    integral: bool = True
    #: The largest value its declared type holds, where that is small
    #: (:data:`_NARROW`).
    limit: Optional[int] = None


Origins = frozenset[Origin]
_NONE: Origins = frozenset()


class Use(NamedTuple):
    """A value reaching a dangerous position: where, and through which calls."""

    origin: Origin
    zone: str
    sink: str
    module: str
    role: str
    path: str
    line: int
    text: str
    #: The function holding the use, as the map names it.
    symbol_id: str
    #: The largest value the position can take, where a declared extent says it.
    capacity: Optional[int]
    #: ``(caller id, path:line)`` of each call the value was passed through,
    #: outermost first; empty when the read's own function uses it.
    via: tuple[tuple[str, str], ...]


@dataclasses.dataclass
class FunctionFacts:
    """What the walk established about one function."""

    symbol_id: str
    path: str
    #: "" when every construct of the body was followed, else why not.
    uncovered: str = ""
    #: A read sits in a lambda: what runs before it is not known, though the
    #: value was followed there.
    unordered: bool = False
    #: Lines of the read calls the walk saw.
    read_lines: set[int] = dataclasses.field(default_factory=set)
    #: call line -> may an UNCHECKED value read before it enter that call, as
    #: an argument or through memory the function does not own.
    carries: dict[int, bool] = dataclasses.field(default_factory=dict)
    #: Lines of the calls a read's data may enter in any form, checked or not.
    carries_data: set[int] = dataclasses.field(default_factory=set)
    #: Where the rows' read names occur in a body that was not walked.
    unread_lines: set[int] = dataclasses.field(default_factory=set)
    #: Lines of calls inside a lambda: it runs at a time the walk does not
    #: know, so what it may be handed then is not known either.
    opaque_lines: set[int] = dataclasses.field(default_factory=set)
    #: Lines of sink calls where a value of the read that is not declared an
    #: integer sat in a sink position: not reported, and not settled either.
    unjudged_lines: set[int] = dataclasses.field(default_factory=set)
    uses: set[Use] = dataclasses.field(default_factory=set)
    #: Reads whose value left the function by memory it does not own, by
    #: return or into a call that was not followed, with nothing bounding it.
    leaves: set[Origin] = dataclasses.field(default_factory=set)
    #: What is bounded at each way out: a check its caller may rely on is one
    #: made on all of them.
    exits: list[Origins] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class CallRow:
    """One source or sink row of a value-flow file."""

    names: frozenset[str]
    receivers: frozenset[str]
    module: str
    out_argument: int = 0
    zone: str = ""
    arguments: tuple[tuple[int, str], ...] = ()
    #: The argument written to, and whether a length counts bytes of it.
    destination: Optional[int] = None
    in_bytes: bool = True


class ZoneWording(NamedTuple):
    """``a <value> is used as <noun>``, and what that does not judge."""

    value: str
    noun: str
    aside: str


@dataclasses.dataclass(frozen=True)
class ValueFlowRows:
    """One ``taint_value_flow/<overlay>.yaml``, parsed."""

    label: str
    sources: tuple[CallRow, ...]
    sinks: tuple[CallRow, ...]
    constructs: Mapping[str, str]
    asserts: frozenset[str]
    returning: frozenset[str]
    debug_only: re.Pattern[str]
    wrappers: frozenset[str]
    no_return: frozenset[str]
    bounding: frozenset[str]
    sizing: re.Pattern[str]
    checking: re.Pattern[str]
    #: Last components of type and function names, beyond the standard's.
    integral_types: frozenset[str]
    flag_types: frozenset[str]
    checked_types: re.Pattern[str]
    casts: frozenset[str]
    unwraps: frozenset[str]
    value_phrase: str
    nouns: Mapping[str, str]
    asides: Mapping[str, str]

    def zones(self) -> frozenset[str]:
        """Every sink zone a claim may name because these rows are loaded."""
        return frozenset(r.zone for r in self.sinks) | frozenset(self.constructs.values())

    def is_integral(self, type_text: str) -> bool:
        """Is this the declared type of an integer, as far as a name says it?"""
        return bool(_INTEGRAL.match(type_text)) or _last(type_text) in self.integral_types

    def is_checked(self, type_text: str) -> bool:
        """Does the type itself carry the check (an overflow-checked integer)?"""
        return bool(self.checked_types.search(type_text))

    def wording(self) -> dict[tuple[str, str], ZoneWording]:
        """How a verdict speaks of each ``(label, zone)`` this walk decides."""
        return {
            (self.label, zone): ZoneWording(
                self.value_phrase, self.nouns[zone], self.asides.get(zone, ""))
            for zone in self.zones()
        }


def load_value_flow_rows(overlays: Sequence[str]) -> list[ValueFlowRows]:
    """The value-flow files of the named overlays (an overlay may ship none)."""
    rows = []
    for name in overlays:
        path = _VALUE_FLOW_DIR / f"{name}.yaml"
        if path.is_file():
            rows.append(_parse_rows(read_catalogue_yaml(path)))
    return rows


def _parse_rows(data: Mapping[str, Any]) -> ValueFlowRows:
    def call_row(entry: Mapping[str, Any]) -> CallRow:
        return CallRow(
            names=frozenset(entry.get("functions") or entry["methods"]),
            receivers=frozenset(entry.get("receiver_types") or ()),
            module=entry["module"],
            out_argument=entry.get("out_argument", 0),
            zone=entry.get("zone", ""),
            arguments=tuple(sorted((entry.get("arguments") or {}).items())),
            destination=entry.get("destination"),
            in_bytes=entry.get("length_in", "bytes") == "bytes",
        )

    return ValueFlowRows(
        label=data["taint_label"],
        sources=tuple(call_row(e) for e in data["sources"]),
        sinks=tuple(call_row(e) for e in data["sinks"]),
        constructs=dict(data["constructs"]),
        asserts=frozenset(data["asserts"]),
        returning=frozenset(data["returning_asserts"]),
        debug_only=re.compile(data["debug_only_name"]),
        wrappers=frozenset(data["condition_wrappers"]),
        no_return=frozenset(data["no_return"]),
        bounding=frozenset(data["bounding"]),
        sizing=re.compile(data["sizing_name"]),
        checking=re.compile(data["checking_name"]),
        integral_types=frozenset(data["integral_types"]),
        flag_types=_FLAGS | frozenset(data["flag_types"]),
        checked_types=re.compile(data["checked_type"]),
        casts=_CASTS | frozenset(data["casts"]),
        unwraps=_UNWRAPS | frozenset(data["unwraps"]),
        value_phrase=data["value_phrase"],
        nouns=dict(data["zone_nouns"]),
        asides=dict(data["zone_asides"]),
    )


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

class _Value(NamedTuple):
    """An expression's origins, by what became of them."""

    #: The value itself, with nothing bounding it: what is reported.
    held: Origins = _NONE
    #: What it was computed from by a call (``PageAlignedSize(size)``): never
    #: reported, but a check of the result is a check of its origin.
    derived: Origins = _NONE
    #: Bounded on the way here. Nothing is reported of it, but it is still the
    #: read's data, which a claim about SENDING it somewhere asks about.
    checked: Origins = _NONE
    #: Held, unchecked, by a PART of this object (``req.cmd`` for ``req``). Not
    #: the value itself, so never reported at a sink position; but whoever is
    #: handed the object is handed it, so it counts wherever the value goes.
    inside: Origins = _NONE

    def any(self) -> Origins:
        """The origins a check of this value would bound."""
        return self.held | self.derived

    def data(self) -> Origins:
        """The origins whose data is in this value in any form."""
        return self.held | self.derived | self.checked | self.inside

    def unchecked(self) -> Origins:
        """What it carries with nothing bounding it, itself or in a part."""
        return self.held | self.inside

    def result(self) -> "_Value":
        """What a computation on this value yields that is not the value."""
        return _Value(_NONE, self.any(), self.checked | self.inside)

    def __or__(self, other: Any) -> "_Value":
        return _Value(self.held | other.held, self.derived | other.derived,
                      self.checked | other.checked, self.inside | other.inside)


_CLEAN = _Value()


@dataclasses.dataclass
class _State:
    """What holds which read at one program point."""

    paths: dict[str, _Value] = dataclasses.field(default_factory=dict)
    #: Reads handed to a call that sizes storage.
    sized: Origins = _NONE
    #: Unchecked reads stored in memory the function does not own.
    away: Origins = _NONE
    #: Reads whose data, checked or not, is in such memory.
    gone: Origins = _NONE
    #: Reads something bounded on EVERY way here: what a caller may rely on.
    bounded: Origins = _NONE
    dead: bool = False
    #: Locals another name may reach: their address, or the variable itself
    #: where a reference parameter may bind it, was handed to a call, or a
    #: lambda captured them by reference. A store into one has left.
    shared: frozenset[str] = frozenset()

    def copy(self) -> "_State":
        return _State(dict(self.paths), self.sized, self.away, self.gone,
                      self.bounded, self.dead, self.shared)

    def drop(self, origins: Origins) -> None:
        """``origins`` are bounded here: no path carries them unchecked."""
        if origins:
            for p, v in self.paths.items():
                if v.held & origins or v.derived & origins:
                    self.paths[p] = _Value(v.held - origins, v.derived - origins,
                                           v.checked | (v.any() & origins), v.inside)
            self.away -= origins
            self.bounded |= origins

    def store(self, path: str, value: _Value) -> None:
        """Overwrite ``path`` and everything under it."""
        for old in [p for p in self.paths if p.startswith(path) and _under(p, path)]:
            del self.paths[old]
        if value.data():
            self.paths[path] = value

    def load(self, path: str) -> _Value:
        """What ``path`` holds, or the object it is a part of; what its own
        parts hold is :attr:`_Value.inside` (``req`` when ``req.cmd`` was read)."""
        out = self.paths.get(path, _CLEAN)
        for i, c in enumerate(path):
            if c in ".*" and path[:i] in self.paths:
                out |= self.paths[path[:i]]
        for part, v in self.paths.items():
            if part != path and _under(part, path):
                out |= _Value(checked=v.checked | v.derived, inside=v.held | v.inside)
        return out


def _under(path: str, root: str) -> bool:
    return path == root or (path.startswith(root) and path[len(root)] in ".*")


def _join(a: _State, b: _State) -> _State:
    if a.dead or b.dead:
        return (b if a.dead else a).copy()
    paths = dict(a.paths)
    for p, v in b.paths.items():
        paths[p] = paths.get(p, _CLEAN) | v
    return _State(paths, a.sized | b.sized, a.away | b.away, a.gone | b.gone,
                  a.bounded & b.bounded, False, a.shared | b.shared)


def _join_all(states: Iterable[_State]) -> _State:
    return functools.reduce(_join, states, _State(dead=True))


# --------------------------------------------------------------------------
# Declarations
# --------------------------------------------------------------------------


class _Declared(NamedTuple):
    """What a name was declared as, as far as the walk needs it."""

    type_text: str
    #: ``T*`` / ``T[]``: indexing and arithmetic on it are unchecked.
    raw: bool
    #: A reference, or a pointer: writing through it leaves the function.
    indirect: bool
    #: What an index into it must stay below, where that is a literal (the
    #: first dimension), and the product of the literal dimensions after it.
    extent: Optional[int] = None
    stride: int = 1
    const: bool = False

    @property
    def limit(self) -> Optional[int]:
        """The largest value a variable declared so can hold, where small."""
        return None if self.raw else _NARROW.get(_bare(self.type_text))

    @property
    def writes_back(self) -> bool:
        """A parameter through which the callee may change the argument."""
        return self.indirect and not self.raw and not self.const


def _bare(type_text: str) -> str:
    """``const std::uint8_t`` -> ``uint8_t``; ``unsigned char`` stays."""
    return " ".join(re.sub(r"\bconst\b|\bstd::", " ", type_text).split())


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _descend(node: Any) -> Iterable[Any]:
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.named_children)


def _short(node: Any, source: bytes) -> str:
    text = " ".join(_text(node, source).split())
    return text if len(text) <= 80 else text[:77] + "..."


def _literal(node: Any, source: bytes, names: Mapping[str, int]) -> Optional[int]:
    """The value of an integer literal, or of a constant ``names`` knows."""
    text = _text(node, source)
    if node.type == "number_literal":
        hit = re.fullmatch(r"(0[xX][0-9a-fA-F]+|[0-9]+)[uUlL]*", text.replace("'", ""))
        if hit is None:
            return None
        return int(str(hit.group(1)), 16 if "x" in text.lower() else 10)
    return names.get(text)


def _extent(
    array: Any, value: Optional[Any], source: bytes, constants: Mapping[str, int],
) -> Optional[int]:
    """How many elements ``T name[N]`` / ``T name[] = {...}`` has."""
    size = array.child_by_field_name("size")
    if size is not None:
        return _literal(size, source, constants)
    if value is not None and value.type == "initializer_list":
        return len([c for c in value.named_children if c.type != "comment"])
    return None


def _declarator(
    node: Any, type_text: str, source: bytes, constants: Mapping[str, int],
    const: bool = False,
) -> Optional[tuple[str, _Declared]]:
    """``(name, declaration)`` of one declarator, or None (a function's)."""
    raw = indirect = False
    extent, stride = None, 1
    value = node.child_by_field_name("value") if node.type == "init_declarator" else None
    while node is not None and node.type not in ("identifier", "field_identifier"):
        if node.type == "array_declarator":
            raw = True
            # The last dimension comes first; the one beside the name indexes.
            stride *= extent or 1
            extent = _extent(node, value, source, constants)
        elif node.type == "pointer_declarator":
            raw = indirect = True
        elif node.type == "reference_declarator":
            indirect = True
        elif node.type not in ("init_declarator", "parenthesized_declarator"):
            return None
        node = node.child_by_field_name("declarator") or next(
            (c for c in node.named_children
             if c.type.endswith("declarator") or c.type == "identifier"), None)
    if node is None:
        return None  # pragma: no cover - a declarator ends in its name
    return _text(node, source), _Declared(
        type_text, raw, indirect, extent, stride, const)


def _declarations(
    node: Any, source: bytes, constants: Mapping[str, int],
) -> list[tuple[str, _Declared]]:
    """The names a ``declaration`` / ``parameter_declaration`` declares."""
    type_node = node.child_by_field_name("type")
    type_text = " ".join(_text(type_node, source).split()) if type_node else ""
    const = any(
        c.type == "type_qualifier" and _text(c, source) in ("const", "constexpr")
        for c in node.children)
    found = []
    for i, child in enumerate(node.children):
        if node.field_name_for_child(i) == "declarator":
            hit = _declarator(child, type_text, source, constants, const)
            if hit is not None:
                found.append(hit)
    return found


def _constants(node: Any, source: bytes) -> dict[str, int]:
    """``kMax -> 4096`` for ``static const uint32_t kMax = 4096;``."""
    out = {}
    if any(_text(c, source) in ("const", "constexpr") for c in node.children):
        for child in node.named_children:
            value = child.child_by_field_name("value") if (
                child.type == "init_declarator") else None
            number = _literal(value, source, {}) if value is not None else None
            if number is not None:
                out[_text(child.child_by_field_name("declarator"), source)] = number
    return out


def _parameters(function: Any, source: bytes) -> list[tuple[str, _Declared]]:
    """The parameters, in order; an unnamed one keeps its slot as ``""``."""
    declarator = function.child_by_field_name("declarator")
    while declarator is not None and declarator.type not in (
        "function_declarator", "abstract_function_declarator",
    ):
        declarator = declarator.child_by_field_name("declarator") or next(
            (c for c in declarator.named_children if c.type.endswith("declarator")), None)
    plist = declarator.child_by_field_name("parameters") if declarator is not None else None
    if plist is None:
        return []
    out = []
    for p in plist.named_children:
        if p.type in ("parameter_declaration", "optional_parameter_declaration"):
            out.extend(_declarations(p, source, {})[:1] or [("", _Declared("", False, False))])
    return out


def _last(name: str) -> str:
    """``ns::Reader<T>&`` -> ``Reader``."""
    return re.sub(r"<.*", "", name, flags=re.S).replace("const", "").strip(" *&").rsplit("::", 1)[-1].strip()


# --------------------------------------------------------------------------
# The walk
# --------------------------------------------------------------------------

class Answer(NamedTuple):
    """What a callee does with one argument."""

    uses: tuple[Use, ...] = ()
    #: The value is stored, returned or passed on out of sight.
    leaves: bool = True
    #: It is bounded on every way back to the caller, or may be changed there
    #: (the parameter is a reference that is not const).
    bounds: bool = False


#: ``(call line, callee name, argument count, argument index, was it handed to a
#: sizing call) -> Answer``: how the walk asks about a callee's parameter.
Follow = Callable[[int, str, int, int, bool], Answer]


class _TooMuchWork(Exception):
    """:data:`MAX_WORK` is spent."""


class _Scope(NamedTuple):
    """What a file declares outside its functions and classes."""

    names: Mapping[str, _Declared]
    constants: Mapping[str, int]
    #: ``using Rdr = ns::Reader;`` / ``typedef ns::Reader Rdr;``: ``Rdr -> ns::Reader``.
    aliases: Mapping[str, str] = {}


class _Walk:
    """One function body, walked once per entry state.

    A handler is found by the node's type: ``_s_<type>`` for a statement
    (:meth:`run`), ``_e_<type>`` for an expression (:meth:`value`). A type with
    neither is evaluated child by child.
    """

    def __init__(
        self, rows: ValueFlowRows, source: bytes, facts: FunctionFacts,
        declared: Mapping[str, _Declared], outer: _Scope,
        follow: Follow, owner: str = "", aliases: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.spent = 0
        #: Type aliases in scope, for a reader's type behind another name.
        self.aliases = aliases or {}
        #: The method names of the reads that have a receiver type.
        self.read_methods = frozenset(
            n for r in rows.sources if r.receivers for n in r.names)
        #: What the last call evaluated was handed by value.
        self.passed = _NONE
        self.owner = owner
        #: Names a loop changes, while its own test is being evaluated.
        self.moving: set[str] = set()
        self.rows = rows
        self.source = source
        self.facts = facts
        self.locals = dict(declared)
        self.outer = outer
        self.follow = follow
        self.breaks: list[list[_State]] = []
        self.continues: list[list[_State]] = []
        #: How many lambda bodies deep the walk is (:meth:`_carry`).
        self.in_lambda = 0

    # -- statements ---------------------------------------------------------

    def _spend(self, work: int) -> None:
        self.spent += work
        if self.spent > MAX_WORK:
            raise _TooMuchWork

    def run(self, node: Any, st: _State) -> _State:
        """The state after ``node``; ``dead`` when control does not pass it."""
        if st.dead:
            return st
        self._spend(1)
        handler: Optional[Callable[[Any, _State], _State]] = getattr(
            self, f"_s_{node.type}", None)
        if handler is not None:
            return handler(node, st)
        self.value(node, st)
        return st

    def _seq(self, nodes: Iterable[Any], st: _State) -> _State:
        for child in nodes:
            st = self.run(child, st)
        return st

    def _s_compound_statement(self, node: Any, st: _State) -> _State:
        before, held = self._open(st)
        st = self._seq(node.named_children, st)
        self._close(before, held, st)
        return st

    def _open(self, st: _State) -> tuple[dict[str, _Declared], dict[str, _Value]]:
        self._spend(len(st.paths))
        return dict(self.locals), dict(st.paths)

    def _close(
        self, before: dict[str, _Declared], held: dict[str, _Value], st: _State,
    ) -> None:
        """End a scope: a name it declared holds nothing more, and one it
        shadowed holds again what it held, less what was bounded inside."""
        for name, decl in self.locals.items():
            if before.get(name) is decl:
                continue
            st.store(name, _CLEAN)
            for path, v in held.items() if name in before else ():
                if _under(path, name):
                    st.paths[path] = _Value(v.held - st.bounded, v.derived - st.bounded,
                                            v.checked | (v.any() & st.bounded), v.inside)
        self.locals = before

    _s_declaration_list = _s_compound_statement

    def _s_comment(self, node: Any, st: _State) -> _State:
        return st

    _s_static_assert_declaration = _s_using_declaration = _s_comment
    _s_type_definition = _s_alias_declaration = _s_preproc_def = _s_comment
    _s_preproc_function_def = _s_preproc_call = _s_preproc_include = _s_comment
    _s_type_identifier = _s_primitive_type = _s_comment

    def _s_expression_statement(self, node: Any, st: _State) -> _State:
        for child in node.named_children:
            self.value(child, st)
        return st

    def _s_declaration(self, node: Any, st: _State) -> _State:
        names = dict(_declarations(node, self.source, self.outer.constants))
        for i, child in enumerate(node.children):
            if node.field_name_for_child(i) != "declarator":
                continue
            value = _CLEAN
            if child.type == "init_declarator":
                init = child.child_by_field_name("value")
                if init is not None:
                    value = self._initial(init, st)
            elif child.type == "array_declarator" and child.child_by_field_name("size"):
                self.value(child.child_by_field_name("size"), st)
            elif child.type == "function_declarator":
                # ``Table t(count);`` parses as a function taking a ``count``.
                value = self._vexing(child, st)
                child = child.child_by_field_name("declarator")
            hit = _declarator(child, "", self.source, {})
            if hit is None:
                continue
            name = hit[0]
            decl = names.get(name) or _Declared(
                _text(node.child_by_field_name("type"), self.source), False, False)
            self.locals[name] = decl
            if self.rows.is_checked(decl.type_text):
                value = value.result()
            elif not (self.rows.is_integral(decl.type_text) or decl.type_text == "auto"):
                value = self._built_from(value, st)
            st.store(name, value)
        return st

    def _vexing(self, declarator: Any, st: _State) -> _Value:
        """What the names in a most vexing parse hold: they are arguments."""
        value = _CLEAN
        for p in declarator.child_by_field_name("parameters").named_children:
            value |= st.load(_text(p, self.source))
        return value

    def _initial(self, init: Any, st: _State) -> _Value:
        if init.type in ("argument_list", "initializer_list"):
            values = [self.value(c, st) for c in init.named_children]
            return values[0] if len(values) == 1 else functools.reduce(
                _Value.__or__, (v.result() for v in values), _CLEAN)
        return self.value(init, st)

    def _s_if_statement(self, node: Any, st: _State) -> _State:
        yes, no = self._condition_field(node, st)
        yes = self.run(node.child_by_field_name("consequence"), yes)
        alternative = node.child_by_field_name("alternative")
        if alternative is not None:
            no = self._seq(alternative.named_children, no)
        return _join(yes, no)

    def _condition_field(self, node: Any, st: _State) -> tuple[_State, _State]:
        cond = node.child_by_field_name("condition")
        if cond is None:  # ``for (;;)`` ends only by ``break``
            return st.copy(), _State(dead=True)
        if cond.type == "condition_clause":
            init = cond.child_by_field_name("initializer")
            if init is not None:
                st = self._seq([init] if init.type != "init_statement"
                               else init.named_children, st)
            cond = cond.child_by_field_name("value") or cond
            if cond.type == "declaration":
                st = self._s_declaration(cond, st)
                return st.copy(), st.copy()
        return self.branch(cond, st)

    def _moves(self, operand: Any) -> bool:
        return any(
            _text(n, self.source) in self.moving for n in _descend(operand)
            if n.type == "identifier")

    def _loop(self, node: Any, st: _State, *, test_first: bool) -> _State:
        """Walk a loop until its entry state stops growing."""
        outer_moving = self.moving
        moving = {
            _text(n.child_by_field_name("argument") or n.child_by_field_name("left"),
                  self.source)
            for n in _descend(node) if n.type in ("update_expression", "assignment_expression")
        }

        def test(state: _State) -> tuple[_State, _State]:
            self.moving = moving
            try:
                return self._condition_field(node, state)
            finally:
                self.moving = outer_moving

        body = node.child_by_field_name("body")
        update = node.child_by_field_name("update")
        entry = st
        after: list[_State] = []
        for _ in range(_MAX_LOOP_PASSES):
            self.breaks.append([])
            self.continues.append([])
            inside, out = test(entry.copy()) if test_first else (
                entry.copy(), _State(dead=True))
            end = _join_all([self.run(body, inside), *self.continues.pop()])
            if update is not None and not end.dead:
                self.value(update, end)
            if not test_first and not end.dead:
                end, out = test(end)
            after = [out, *self.breaks.pop()]
            grown = _join(entry, end)
            if grown == entry:
                break
            entry = grown
        return _join_all(after)

    def _s_while_statement(self, node: Any, st: _State) -> _State:
        return self._loop(node, st, test_first=True)

    def _s_do_statement(self, node: Any, st: _State) -> _State:
        return self._loop(node, st, test_first=False)

    def _s_for_statement(self, node: Any, st: _State) -> _State:
        init = node.child_by_field_name("initializer")
        before, held = self._open(st)
        if init is not None:
            st = self.run(init, st)
        st = self._loop(node, st, test_first=True)
        self._close(before, held, st)
        return st

    def _s_for_range_loop(self, node: Any, st: _State) -> _State:
        self.value(node.child_by_field_name("right"), st)
        before, held = self._open(st)
        for name, decl in _declarations(node, self.source, {}):
            self.locals[name] = decl
            st.store(name, _CLEAN)
        self.breaks.append([])
        self.continues.append([])
        entry = st
        for _ in range(_MAX_LOOP_PASSES):
            end = _join_all([
                self.run(node.child_by_field_name("body"), entry.copy()), *self.continues[-1]])
            grown = _join(entry, end)
            if grown == entry:
                break
            entry = grown
        self.continues.pop()
        out = _join_all([entry, *self.breaks.pop()])
        self._close(before, held, out)
        return out

    def _s_switch_statement(self, node: Any, st: _State) -> _State:
        cond = node.child_by_field_name("condition")
        inner = cond.child_by_field_name("value") or cond
        # Each arm is a value the author named.
        st.drop(self.value(inner, st).any())
        self.breaks.append([])
        state, default = _State(dead=True), False
        for arm in node.child_by_field_name("body").named_children:
            if arm.type == "case_statement":
                default = default or arm.child_by_field_name("value") is None
                state = _join(state, st)
                label = arm.child_by_field_name("value")
                state = self._seq((c for c in arm.named_children if c != label), state)
            else:
                state = self.run(arm, state)
        ends = [state, *self.breaks.pop()]
        return _join_all(ends if default else [st, *ends])

    def _s_break_statement(self, node: Any, st: _State) -> _State:
        if self.breaks:
            self.breaks[-1].append(st)
        return _State(dead=True)

    def _s_continue_statement(self, node: Any, st: _State) -> _State:
        if self.continues:
            self.continues[-1].append(st)
        return _State(dead=True)

    def _s_return_statement(self, node: Any, st: _State) -> _State:
        for child in node.named_children:
            self._leave(self.value(child, st), st)
        self._exit(st)
        return _State(dead=True)

    def _exit(self, st: _State) -> None:
        """Control goes back to the caller here."""
        if not st.dead:
            self.facts.leaves |= st.away
            self.facts.exits.append(st.bounded)

    _s_co_return_statement = _s_return_statement

    def _s_throw_statement(self, node: Any, st: _State) -> _State:
        self._s_expression_statement(node, st)
        return _State(dead=True)

    def _s_goto_statement(self, node: Any, st: _State) -> _State:
        self.facts.uncovered = self.facts.uncovered or "goto"
        return _State(dead=True)

    def _s_try_statement(self, node: Any, st: _State) -> _State:
        entry = st.copy()
        done = self.run(node.child_by_field_name("body"), st)
        thrown = _join(entry, done)
        ends = [done] + [
            self.run(c.child_by_field_name("body"), thrown.copy())
            for c in node.named_children if c.type == "catch_clause"
        ]
        return _join_all(ends)

    def _s_preproc_ifdef(self, node: Any, st: _State) -> _State:
        """Both sides of ``#if`` are builds someone makes: walk each, join."""
        skip = {node.child_by_field_name("name"), node.child_by_field_name("condition")}
        alternative = node.child_by_field_name("alternative")
        taken = self._seq(
            (c for c in node.named_children if c not in skip and c != alternative), st.copy())
        other = self.run(alternative, st.copy()) if alternative is not None else st
        return _join(taken, other)

    _s_preproc_if = _s_preproc_elif = _s_preproc_elifdef = _s_preproc_ifdef

    def _s_preproc_else(self, node: Any, st: _State) -> _State:
        return self._seq(node.named_children, st)

    _s_else_clause = _s_labeled_statement = _s_preproc_else

    # -- conditions ---------------------------------------------------------

    def branch(self, node: Any, st: _State) -> tuple[_State, _State]:
        """The states where ``node`` is true and where it is false."""
        kind = node.type
        self._spend(1 + len(st.paths))
        if kind in ("parenthesized_expression", "condition_clause") and node.named_children:
            return self.branch(node.named_children[-1], st)
        op = self._operator(node)
        if kind == "unary_expression" and op in ("!", "not"):
            yes, no = self.branch(node.child_by_field_name("argument"), st)
            return no, yes
        if kind == "binary_expression":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if op in ("&&", "and"):
                yes, no = self.branch(left, st)
                both, second = self.branch(right, yes)
                return both, _join(no, second)
            if op in ("||", "or"):
                yes, no = self.branch(left, st)
                second, neither = self.branch(right, no)
                return _join(yes, second), neither
            if op in _COMPARISONS:
                a, b = self.value(left, st).any(), self.value(right, st).any()
                # ``i < len`` ends a loop with ``len <= i``, and ``i`` went
                # wherever ``len`` let it: a moving bound is none.
                a = a if not self._moves(right) else _NONE
                b = b if not self._moves(left) else _NONE
                yes, no = st.copy(), st.copy()
                if op in ("<", "<=", "=="):
                    yes.drop(a)
                if op in (">", ">=", "=="):
                    yes.drop(b)
                if op in (">", ">=", "!="):
                    no.drop(a)
                if op in ("<", "<=", "!="):
                    no.drop(b)
                return yes, no
        if kind == "call_expression":
            name, qualified, receiver = self._callee(node)
            args = node.child_by_field_name("arguments")
            if name in self.rows.wrappers and args is not None and args.named_children:
                return self.branch(args.named_children[0], st)
            value = self.value(node, st)
            passed = self.passed
            reads = self._row(self.rows.sources, name, qualified, receiver) is not None
            if not reads and not self.rows.sizing.search(name):
                # ``IsSane(v)``: which answer means "good" is not known.
                st.drop(passed)
            st.drop(value.derived)
            return st.copy(), st.copy()
        value = self.value(node, st)
        st.drop(value.derived)
        no = st.copy()
        no.drop(value.held)  # false is zero
        return st.copy(), no

    # -- expressions --------------------------------------------------------

    def _operator(self, node: Any) -> str:
        op = node.child_by_field_name("operator")
        return _text(op, self.source) if op is not None else ""

    def path_of(self, node: Any) -> Optional[str]:
        """The memory path an lvalue names, or None."""
        kind = node.type
        if kind in ("identifier", "field_identifier", "this", "qualified_identifier"):
            return _text(node, self.source)
        if kind == "parenthesized_expression" and len(node.named_children) == 1:
            return self.path_of(node.named_children[0])
        if kind == "field_expression":
            base = self.path_of(node.child_by_field_name("argument"))
            if base is None:
                return None
            arrow = "*" if any(c.type == "->" for c in node.children) else ""
            return f"{base}{arrow}.{_text(node.child_by_field_name('field'), self.source)}"
        if kind == "pointer_expression" and self._operator(node) == "*":
            inner = node.child_by_field_name("argument")
            base = self.path_of(inner)
            return None if base is None else f"{base}*"
        return None

    def pointee_of(self, node: Any) -> Optional[str]:
        """The path an OUT-ARGUMENT writes: ``x`` for ``&x``, ``p*`` for ``p``."""
        node = self._uncast(node)
        if node.type == "pointer_expression" and self._operator(node) == "&":
            return self.path_of(node.child_by_field_name("argument"))
        base = self.path_of(node)
        return None if base is None else f"{base}*"

    def _uncast(self, node: Any) -> Any:
        while True:
            if node.type == "parenthesized_expression" and len(node.named_children) == 1:
                node = node.named_children[0]
            elif node.type == "cast_expression":
                node = node.child_by_field_name("value")
            elif node.type == "call_expression" and self._callee(node)[0] in self.rows.casts:
                args = node.child_by_field_name("arguments").named_children
                if len(args) != 1:
                    return node
                node = args[0]
            else:
                return node

    def _root(self, path: str) -> str:
        return re.split(r"[.*]", path, maxsplit=1)[0]

    def _is_own(self, path: str, st: _State) -> bool:
        """Memory only this function names: a by-value local or parameter
        whose address no call or lambda was handed (:attr:`_State.shared`)."""
        if self._root(path) in st.shared:
            return False
        decl = self.locals.get(self._root(path))
        if decl is None:
            return False
        return not decl.indirect or (path == self._root(path) and decl.raw)

    def _declared(self, name: str) -> Optional[_Declared]:
        return self.locals.get(name) or self.outer.names.get(name)

    def _base(self, node: Any) -> Optional[_Declared]:
        """The declaration of ``node`` if it is a name DECLARED as a raw array
        or pointer; indexing and arithmetic on anything else is not reported."""
        node = self._uncast(node)
        decl = self._declared(_text(node, self.source)) if node.type == "identifier" else None
        return decl if decl is not None and decl.raw else None

    def _most(self, node: Any) -> Optional[int]:
        """The largest value ``node`` can have, where its type or digits say it."""
        kind = node.type
        if kind == "parenthesized_expression" and len(node.named_children) == 1:
            return self._most(node.named_children[0])
        if kind == "number_literal":
            return _literal(node, self.source, {})
        if kind == "identifier":
            name = _text(node, self.source)
            decl = self._declared(name)
            limit = decl.limit if decl is not None else None
            return limit if limit is not None else self.outer.constants.get(name)
        if kind == "cast_expression":
            return self._narrowest(
                _text(node.child_by_field_name("type"), self.source),
                node.child_by_field_name("value"))
        if kind == "call_expression":
            name, qualified, _ = self._callee(node)
            args = node.child_by_field_name("arguments").named_children
            if len(args) == 1 and (name in self.rows.casts or _bare(qualified) in _NARROW):
                hit = re.search(r"<(.*)>$", _text(
                    node.child_by_field_name("function"), self.source), re.S)
                return self._narrowest(hit.group(1) if hit else qualified, args[0])
        if kind == "binary_expression" and self._operator(node) in ("+", "*"):
            a = self._most(node.child_by_field_name("left"))
            b = self._most(node.child_by_field_name("right"))
            if a is not None and b is not None:
                return a + b if self._operator(node) == "+" else a * b
        return None

    def _narrowest(self, type_text: str, value: Any) -> Optional[int]:
        known = [n for n in (_NARROW.get(_bare(type_text)), self._most(value)) if n is not None]
        return min(known, default=None)

    def _built_from(self, value: _Value, st: _State) -> _Value:
        """An object constructed from the value: ``std::vector<char> v(len)``,
        ``Span s(p, len)``. Its members hold it, and it may be that long."""
        self._leave(value, st)
        st.sized |= value.held
        return value.result()

    def _leave(self, value: _Value, st: _State) -> None:
        held = value.unchecked()
        st.gone |= value.data()
        st.away |= held
        self.facts.leaves |= held

    def _share(self, args: list[Any], st: _State) -> None:
        """A call that is not a sink may keep what it is handed: ``&x``, or
        ``x`` itself bound to a reference parameter. Either way a later store
        into ``x`` is seen there, so ``x`` is no longer the function's own."""
        for a in map(self._uncast, args):
            if a.type == "pointer_expression" and self._operator(a) == "&":
                a = a.child_by_field_name("argument")
            path = self.path_of(a)
            if path is not None and self._root(path) in self.locals:
                st.shared |= {self._root(path)}

    def _hand_over(self, entering: _Value, stayed: Origins, st: _State, sink: bool) -> None:
        """What went into a call may be kept there (a container, a holder, a
        buffer) and handed on by a later call. Only a callee that was followed
        and seen to keep nothing (``stayed``) is proof that it was not.

        A sink row's length is used, not kept; what its pointers point at is
        copied, so the data is somewhere else now, but nothing unchecked is
        stored by name.
        """
        st.gone |= entering.data() - stayed
        if not sink:
            kept = entering.unchecked() - stayed
            st.away |= kept
            self.facts.leaves |= entering.inside - stayed

    def _report(
        self, held: Origins, st: _State, zone: str, sink: str, module: str,
        role: str, node: Any, used: Any, capacity: Optional[int] = None,
    ) -> None:
        """``used`` (an operand of ``node``) holds ``held`` in a sink position.

        Nothing is said of a value that was not declared an integer, nor of one
        whose type is too small to matter there: any allocation, or a position
        whose declared extent (``capacity``) it cannot pass.
        """
        most = self._most(used)
        if any(not o.integral for o in held):
            self.facts.unjudged_lines.add(node.start_point[0] + 1)
        held = frozenset(o for o in held if o.integral)
        if zone == self.rows.constructs["array_new"]:
            held = _NONE if most is not None else frozenset(
                o for o in held if o.limit is None)
        else:
            # A value that sized a buffer fits that buffer; it says nothing of
            # one whose extent is declared, which is judged by that extent.
            if capacity is None:
                held = held - st.sized
            if capacity is not None and most is not None:
                held = held if most > capacity else _NONE
            elif capacity is not None:
                held = frozenset(o for o in held if o.limit is None or o.limit > capacity)
        for origin in held:
            self.facts.uses.add(Use(
                origin, zone, sink, module, role, self.facts.path,
                node.start_point[0] + 1, _short(node, self.source),
                self.facts.symbol_id, capacity, (),
            ))

    def value(self, node: Any, st: _State) -> _Value:
        """Evaluate ``node`` in order, updating ``st``; what its value holds."""
        self._spend(1)
        handler: Optional[Callable[[Any, _State], _Value]] = getattr(
            self, f"_e_{node.type}", None)
        if handler is not None:
            return handler(node, st)
        path = self.path_of(node)
        if path is not None:
            if node.type in ("field_expression", "pointer_expression"):
                self.value(node.child_by_field_name("argument"), st)
            self._spend(len(st.paths))
            return st.load(path)
        # No form of the value the walk knows, but made of its parts.
        return functools.reduce(
            _Value.__or__, [self.value(c, st) for c in node.named_children], _CLEAN).result()

    def _e_parenthesized_expression(self, node: Any, st: _State) -> _Value:
        value = _CLEAN
        for child in node.named_children:
            value = self.value(child, st)
        return value

    _e_comma_expression = _e_parenthesized_expression

    def _e_cast_expression(self, node: Any, st: _State) -> _Value:
        return self.value(node.child_by_field_name("value"), st)

    def _e_sizeof_expression(self, node: Any, st: _State) -> _Value:
        return _CLEAN

    _e_alignof_expression = _e_type_descriptor = _e_sizeof_expression
    _e_template_argument_list = _e_sizeof_expression

    def _e_unary_expression(self, node: Any, st: _State) -> _Value:
        value = self.value(node.child_by_field_name("argument"), st)
        return value if self._operator(node) in ("-", "+", "~") else value.result()

    def _e_update_expression(self, node: Any, st: _State) -> _Value:
        return self.value(node.child_by_field_name("argument"), st)

    def _e_lambda_expression(self, node: Any, st: _State) -> _Value:
        """The body runs at a time the walk does not know.

        What it mentions may be checked or changed there, so it is dropped,
        and counted as having left. Its own reads are walked with a fresh
        state, as a function of their own.
        """
        body = node.child_by_field_name("body")
        self._spend(len(st.paths))
        words = set(re.findall(r"\w+", _text(node, self.source)))
        mentioned = _CLEAN
        for path, value in st.paths.items():
            if self._root(path) in words:
                mentioned |= value
        captures = node.child_by_field_name("captures")
        if captures is not None and "&" in _text(captures, self.source):
            st.shared |= frozenset(w for w in words if w in self.locals)
        self._leave(mentioned, st)
        for path, value in list(st.paths.items()):
            if value.held & mentioned.held:
                st.paths[path] = value._replace(held=value.held - mentioned.held)
        seen = len(self.facts.read_lines)
        saved, self.locals = self.locals, {**self.locals, **dict(
            _parameters(node, self.source))}
        breaks, self.breaks = self.breaks, []
        continues, self.continues = self.continues, []
        exits, self.facts.exits = self.facts.exits, []
        self.in_lambda += 1
        self.run(body, _State())
        self.in_lambda -= 1
        self.locals, self.breaks, self.continues = saved, breaks, continues
        self.facts.exits = exits
        self.facts.unordered |= len(self.facts.read_lines) > seen
        return _CLEAN

    def _e_conditional_expression(self, node: Any, st: _State) -> _Value:
        yes, no = self.branch(node.child_by_field_name("condition"), st)
        # GNU's ``a ?: b`` has no middle: its value is ``a`` where ``a`` holds.
        middle = node.child_by_field_name("consequence") or node.child_by_field_name("condition")
        value = self.value(middle, yes) | self.value(
            node.child_by_field_name("alternative"), no)
        self._become(st, _join(yes, no))
        return value

    @staticmethod
    def _become(st: _State, new: _State) -> None:
        st.paths, st.sized, st.away = new.paths, new.sized, new.away
        st.gone, st.dead = new.gone, new.dead

    def _e_binary_expression(self, node: Any, st: _State) -> _Value:
        op = self._operator(node)
        if op in _COMPARISONS or op in ("&&", "||", "and", "or"):
            yes, no = self.branch(node, st)
            # What one outcome bounds: carried before, and not after both.
            tested = _load_all(st) - (_load_all(yes) & _load_all(no))
            self._become(st, _join(yes, no))
            # ``bool ok = len <= kMax;``: testing ``ok`` later tests ``len``.
            return _Value(_NONE, tested)
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        a, b = self.value(left, st), self.value(right, st)
        if op in ("+", "-"):
            for pointer, other, held in ((left, right, b.held), (right, left, a.held)):
                base = self._base(pointer) if held else None
                if base is not None:
                    self._report(held, st, self.rows.constructs["pointer_arithmetic"],
                                 "pointer arithmetic", "", "offset", node, other, base.extent)
                    return (a | b).result()
        if op in _MASKS and not (a.any() and b.any()):
            return (a | b).result()
        return a | b

    def _e_assignment_expression(self, node: Any, st: _State) -> _Value:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        op = self._operator(node)
        value = self._initial(right, st)
        old = self.value(left, st) if op != "=" or self.path_of(left) is None else _CLEAN
        if op in ("+=", "-=") and value.held and self._base(left) is not None:
            self._report(value.held, st, self.rows.constructs["pointer_arithmetic"],
                         "pointer arithmetic", "", "offset", node, right)
            return value.result()
        if op[:-1] in _MASKS and not value.any():
            value = old.result()
        elif op != "=":
            value |= old
        path = self.path_of(left)
        if path is None:
            self._leave(value, st)
            return value
        decl = self.locals.get(path)
        if decl is not None and self.rows.is_checked(decl.type_text):
            value = value.result()
        st.store(path, value)
        if value.data() and not self._is_own(path, st):
            self._leave(value, st)
        return value

    def _e_subscript_expression(self, node: Any, st: _State) -> _Value:
        element = self.value(node.child_by_field_name("argument"), st)
        base = self._base(node.child_by_field_name("argument"))
        indices = node.child_by_field_name("indices") or node.child_by_field_name("index")
        children = indices.named_children if indices.type == "subscript_argument_list" else [indices]
        for index in children:
            at = self.value(index, st)
            element |= at
            if at.held and base is not None:
                self._report(at.held, st, self.rows.constructs["raw_index"],
                             "raw array index", "", "index", node, index,
                             base.extent - 1 if base.extent else None)
        return element.result()

    def _e_new_expression(self, node: Any, st: _State) -> _Value:
        declarator = node.child_by_field_name("declarator")
        length = declarator.child_by_field_name("length") if declarator is not None else None
        for child in node.named_children:
            if child.type in ("argument_list", "initializer_list"):
                self._built_from(self._initial(child, st), st)
        if length is not None:
            held = self.value(length, st).held
            self._report(held, st, self.rows.constructs["array_new"], "new[]", "",
                         "element count", node, length)
            st.sized |= held
        return _CLEAN

    def _e_initializer_list(self, node: Any, st: _State) -> _Value:
        return self._initial(node, st)

    def _e_compound_literal_expression(self, node: Any, st: _State) -> _Value:
        value = self._initial(node.child_by_field_name("value"), st)
        type_node = node.child_by_field_name("type")
        if self.rows.is_integral(_text(type_node, self.source)):
            return value
        if self.rows.is_checked(_text(type_node, self.source)):
            return value.result()
        return self._built_from(value, st)

    # -- calls --------------------------------------------------------------

    def _callee(self, call: Any) -> tuple[str, str, Any]:
        """``(last name, qualified name without template arguments, receiver)``."""
        fn = call.child_by_field_name("function")
        receiver = None
        if fn.type == "field_expression":
            receiver = fn.child_by_field_name("argument")
            fn = fn.child_by_field_name("field")
        qualified = re.sub(r"<[^<>]*>", "", re.sub(
            r"<[^<>]*(?:<[^<>]*>[^<>]*)*>", "", _text(fn, self.source)))
        qualified = "".join(qualified.split())
        return qualified.rsplit("::", 1)[-1], qualified, receiver

    def _row(
        self, rows: Sequence[CallRow], name: str, qualified: str, receiver: Any,
    ) -> Optional[CallRow]:
        for row in rows:
            if row.receivers:
                if name not in row.names:
                    continue
                if receiver is None:
                    # ``Get(&n)`` in a method of the reading class itself.
                    if self.owner in row.receivers:
                        return row
                    continue
                path = self.path_of(receiver)
                decl = self.locals.get(path or "")
                if decl is not None and self._type_name(decl.type_text) in row.receivers:
                    return row
            elif receiver is None and any(
                (qualified == n or qualified.endswith("::" + n)) for n in row.names
            ):
                return row
        return None

    def _type_name(self, type_text: str) -> str:
        """The class a declared type names, through one alias in scope."""
        name = _last(type_text)
        return _last(self.aliases[name]) if name in self.aliases else name

    def _e_call_expression(self, node: Any, st: _State) -> _Value:
        value, self.passed = self._call(node, st)
        return value

    def _call(self, node: Any, st: _State) -> tuple[_Value, Origins]:
        """``(the result, what was handed over by value)``."""
        rows = self.rows
        name, qualified, receiver = self._callee(node)
        args_node = node.child_by_field_name("arguments")
        args = [c for c in args_node.named_children if c.type != "comment"] if (
            args_node is not None) else []
        line = node.start_point[0] + 1
        base = self.value(receiver, st) if receiver is not None else _CLEAN
        if receiver is None and node.child_by_field_name("function").type not in (
            "identifier", "qualified_identifier", "template_function",
        ):
            self.value(node.child_by_field_name("function"), st)
        if rows.debug_only.search(name):
            return _CLEAN, _NONE
        if name in rows.casts or rows.is_integral(qualified):
            values = [self.value(a, st) for a in args]
            return (values[0] if len(values) == 1 else _CLEAN), _NONE
        if name in rows.asserts | rows.returning and args:
            passing, failing = self.branch(args[0], st)
            if name in rows.returning:
                self._exit(failing)
            self._become(st, passing)
            return _CLEAN, _NONE
        if name in rows.wrappers and args:
            return self.value(args[0], st), _NONE
        row = self._row(rows.sources, name, qualified, receiver)
        if row is not None:
            return self._read(node, row, qualified, args, st), _NONE
        if name in self.read_methods and (receiver is not None or self.owner):
            # A read's name on a receiver the walk cannot type: maybe a read,
            # whose value is then not followed. Said, never taken as no read.
            self.facts.unread_lines.add(line)
        values = [self.value(a, st) for a in args]
        if receiver is not None and not args and name in rows.unwraps:
            # ``*elt`` spelled as a call, on what a read returned. A checked
            # integer holds nothing here, so its ``value()`` yields nothing.
            return base, _NONE
        if name in rows.no_return:
            st.dead = True
            return _CLEAN, _NONE
        passed = functools.reduce(_Value.__or__, values, _CLEAN)
        if name in rows.bounding:
            whole = all(v.any() for v in values)
            return (passed if whole else passed.result()), passed.any()
        # ``Send(&len)``: the callee can read it there, or bound it in place.
        targets = [
            path for a in map(self._uncast, args)
            if a.type == "pointer_expression" and self._operator(a) == "&"
            and (path := self.path_of(a.child_by_field_name("argument"))) is not None
        ]
        entering = functools.reduce(_Value.__or__, map(st.load, targets), passed | base)
        self._carry(line, entering, st)
        sink = self._row(rows.sinks, name, qualified, receiver)
        if sink is not None:
            for index, role in sink.arguments:
                if index < len(values):
                    self._report(
                        values[index].held, st, sink.zone, qualified, sink.module, role,
                        node, args[index], self._room(sink, role, args))
            self._hand_over(entering, _NONE, st, sink=True)
        else:
            stayed = self._enter(node, name, args, values, st)
            self._hand_over(entering, stayed, st, sink=False)
            self._share([receiver, *args] if receiver is not None else args, st)
            if not rows.sizing.search(name) and rows.checking.search(name):
                st.drop(passed.any())
            for path in targets:
                st.store(path, _CLEAN)
        if rows.sizing.search(name):
            st.sized |= passed.any()
            return _CLEAN, passed.any()
        return (passed | base).result(), passed.any()

    def _room(self, sink: CallRow, role: str, args: list[Any]) -> Optional[int]:
        """The length ``sink``'s destination has room for, if declared."""
        if sink.destination is None or role.endswith("pointer"):
            return None
        base = self._base(args[sink.destination])
        if base is None or base.extent is None:
            return None
        width = _WIDTHS.get(_bare(base.type_text), 1) if sink.in_bytes else 1
        return base.extent * base.stride * width

    def _carry(self, line: int, enters: _Value, st: _State) -> None:
        if self.in_lambda:
            self.facts.opaque_lines.add(line)
            return
        self.facts.carries[line] = self.facts.carries.get(line, False) or bool(
            enters.unchecked() or st.away)
        if enters.data() or st.gone:
            self.facts.carries_data.add(line)

    def _enter(
        self, node: Any, name: str, args: list[Any], values: list[_Value], st: _State,
    ) -> Origins:
        """Follow the arguments that hold a read into the callee's parameters.

        What the callee bounds on every way back is bounded in ``st``. A check
        its result tells of is :meth:`branch`'s business. Returns the reads the
        callee was followed and seen not to keep.
        """
        line = node.start_point[0] + 1
        here = (self.facts.symbol_id, f"{self.facts.path}:{line}")
        bounded = _NONE
        stayed = set()
        left = set()
        for index, value in enumerate(values):
            for origin in value.held:
                answer = self.follow(line, name, len(args), index, origin in st.sized)
                if answer.leaves:
                    self.facts.leaves.add(origin)
                    left.add(origin)
                else:
                    stayed.add(origin)
                if answer.bounds:
                    bounded |= {origin}
                self.facts.uses.update(
                    use._replace(origin=origin, via=(here, *use.via))
                    for use in answer.uses if self._matters(origin, use))
        st.drop(bounded)
        return frozenset(stayed - left)

    def _matters(self, origin: Origin, use: Use) -> bool:
        """:meth:`_report`'s rule, for the caller's value in a callee's use."""
        if not origin.integral or origin.limit is None:
            return origin.integral
        if use.zone == self.rows.constructs["array_new"]:
            return False
        return use.capacity is None or origin.limit > use.capacity

    def _read(
        self, node: Any, row: CallRow, qualified: str, args: list[Any], st: _State,
    ) -> _Value:
        """A read: its out-argument holds the value, or its result does.

        ``auto n = Get<uint32_t>(reader)`` names the type and fills nothing.
        """
        line = node.start_point[0] + 1

        def origin(integral: bool, limit: Optional[int] = None) -> Origins:
            read = Origin(node.start_byte, line, _short(node, self.source), qualified,
                          integral, limit)
            st.bounded -= {read}
            return frozenset({read})

        returned = re.search(r"^[\w:]+\s*<(.*)>$", _text(
            node.child_by_field_name("function"), self.source), re.S)
        out = None if returned or not args else args[row.out_argument]
        enters = _CLEAN
        for arg in args:
            if arg != out:
                enters |= self.value(arg, st)
        self.facts.read_lines.add(line)
        self._carry(line, enters, st)
        if out is None:
            as_type = returned.group(1).strip() if returned else ""
            return _Value(origin(self.rows.is_integral(as_type), _NARROW.get(_bare(as_type))))
        path = self.pointee_of(out)
        if path is None:
            # ``Read(r, &v[i])``, ``Read(r, p->get())``: what is filled has no
            # name the walk could follow.
            self.value(out, st)
            self._leave(_Value(origin(False)), st)
            return _CLEAN
        decl = self.locals.get(self._root(path))
        if path.rstrip("*") != self._root(path):
            decl = None  # a field: its own declaration is not looked up
        if decl is not None and _last(decl.type_text) in self.rows.flag_types:
            # No length or index, but still the read's data.
            value = _Value(checked=origin(False))
        elif decl is not None:
            limit = _NARROW.get(_bare(decl.type_text))
            value = _Value(origin(self.rows.is_integral(decl.type_text), limit))
        else:
            value = _Value(origin(False))
        st.store(path, value)
        if not self._is_own(path, st):
            self._leave(value, st)
        return _CLEAN


def _load_all(st: _State) -> Origins:
    out = _NONE
    for v in st.paths.values():
        out |= v.any()
    return out


# --------------------------------------------------------------------------
# The repository
# --------------------------------------------------------------------------


class _Function(NamedTuple):
    """One C++ function definition of the map, with its parse."""

    symbol_id: str
    path: str
    source: bytes
    node: Any
    outer: _Scope
    #: The enclosing class's ``typedef X T;`` / ``using T = X;``.
    aliases: Mapping[str, str]
    #: Every definition on this one's lines, when the map's span cannot tell
    #: which is this symbol: then none of them is walked as it.
    shared: tuple[Any, ...] = ()


def _function_name(node: Any, source: bytes) -> str:
    """The last name of a ``function_definition`` (``Read`` for ``ns::C::Read``)."""
    declarator = node.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "function_declarator":
        declarator = declarator.child_by_field_name("declarator")
    name = declarator.child_by_field_name("declarator") if declarator is not None else None
    return _last(_text(name, source)) if name is not None else ""


def _pair_by_name(
    symbols: Sequence[tuple[str, str]], nodes: Sequence[Any], source: bytes,
) -> list[tuple[str, Any, tuple[Any, ...]]]:
    """``(symbol id, definition, shared)`` for the symbols and definitions of
    one span. One of each is a pair; several are paired by their last name
    where that is unique to one of each, and the rest are ``shared``: which
    body is which symbol is not known, so none is walked as one."""
    if len(symbols) == 1 and len(nodes) == 1:
        return [(symbols[0][0], nodes[0], ())]
    names = [_function_name(n, source) for n in nodes]
    out = []
    for symbol, name in symbols:
        hits = [n for n, defined in zip(nodes, names, strict=True) if defined == _last(name)]
        unique = sum(_last(other) == _last(name) for _, other in symbols) == 1
        out.append((symbol, hits[0], ()) if len(hits) == 1 and unique
                   else (symbol, nodes[0], tuple(nodes)))
    return out


def _owner(symbol_id: str) -> str:
    """``Reader`` for ``cpp:a.cc:1-9:ns..Reader..Get:method``."""
    scopes = symbol_id.split(":")[3].split("..")
    return _last(scopes[-2]) if len(scopes) > 1 else ""


class ValueFlowResult(NamedTuple):
    """What :func:`analyze_value_flow` established, for :func:`arbitrate`."""

    rows: ValueFlowRows
    facts: dict[str, FunctionFacts]


def _file_scope(root: Any, source: bytes) -> _Scope:
    """The variables declared outside any function or class of one file."""
    names: dict[str, _Declared] = {}
    constants: dict[str, int] = {}
    aliases: dict[str, str] = {}
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "declaration":
            found.append(node)
            constants.update(_constants(node, source))
        elif node.type in ("alias_declaration", "type_definition"):
            aliases.update(_aliases_of(node, source))
        elif node.type in (
            "translation_unit", "namespace_definition", "declaration_list",
            "linkage_specification", "preproc_if", "preproc_ifdef", "preproc_else",
        ):
            stack.extend(node.named_children)
    for node in found:  # an extent may be a constant declared further down
        names.update(_declarations(node, source, constants))
    return _Scope(names, constants, aliases)


def _aliases_of(node: Any, source: bytes) -> dict[str, str]:
    """``{T: X}`` for one ``typedef X T;`` or ``using T = X;``."""
    target = node.child_by_field_name("type")
    name = node.child_by_field_name(
        "declarator" if node.type == "type_definition" else "name")
    if target is None or name is None:  # pragma: no cover - tree-sitter fills a MISSING node
        return {}
    return {_text(name, source): _text(target, source)}


def _class_aliases(function: Any, source: bytes) -> dict[str, str]:
    """``T -> X`` for each ``typedef X T;`` in the classes around a function."""
    out: dict[str, str] = {}
    node = function.parent
    while node is not None:
        if node.type == "field_declaration_list":
            for child in node.named_children:
                if child.type in ("type_definition", "alias_declaration"):
                    for name, target in _aliases_of(child, source).items():
                        out.setdefault(name, target)
        node = node.parent
    return out


class _Repo:
    """Parses the C++ files asked for, once each, and finds callees in the map.

    ONLY WHAT IS READ IS BUILT. The files worth a look are the ones whose text
    holds a read call (:attr:`reading`); of their functions, the ones whose
    lines name a read (:attr:`walked`) are walked. Calls are indexed from those
    and from what they reach in :data:`MAX_DEPTH` calls, one scan of the edges
    per call deep, and from any other function when the walk asks of it (a
    callee found through a typedef). A map of millions of edges holds a few
    thousand reading functions, so nothing is kept per edge of the rest.
    """

    def __init__(
        self, root: Path, nodes: Sequence[Mapping[str, Any]],
        edges: Sequence[Mapping[str, Any]], rows: ValueFlowRows,
    ) -> None:
        import tree_sitter
        from tree_sitter_language_pack import get_language

        self._parser = tree_sitter.Parser(get_language("cpp"))
        self.root = root
        self.rows = rows
        names = sorted({n.rsplit("::", 1)[0] if "::" in n else n
                        for row in rows.sources for n in row.names})
        #: Any of the rows' read calls, textually: which files and unparsed
        #: bodies are worth a look at all.
        self.reads = re.compile(rb"\b(?:" + "|".join(names).encode() + rb")\s*[(<]")
        #: Any word of a read's name: a function whose lines hold none makes no
        #: read call and names no reader's method, so it needs no walk.
        words = sorted({w for row in rows.sources for n in row.names for w in n.split("::")})
        self.mentions = re.compile(rb"\b(?:" + "|".join(words).encode() + rb")\b")
        #: The last :data:`MAX_FILES` parses, the oldest first (a dict keeps
        #: insertion order: a file asked for again is taken out and put back).
        self._files: dict[str, dict[str, _Function]] = {}
        self._asked: dict[tuple[str, int, bool, int], Answer] = {}
        #: path -> (start line, end line) -> [(symbol id, name)]
        self.symbols: dict[str, dict[tuple[int, int], list[tuple[str, str]]]] = (
            defaultdict(lambda: defaultdict(list)))
        self.path_of: dict[str, str] = {}
        self.by_qualified: dict[str, list[str]] = defaultdict(list)
        for n in nodes:
            if n.get("language") == "cpp" and n.get("kind") in ("function", "method"):
                span = n.get("span") or {}
                key = (span.get("start_line", 0), span.get("end_line", 0))
                self.symbols[n["path"]][key].append((n["id"], n.get("name") or ""))
                self.path_of[n["id"]] = n["path"]
                self.by_qualified[n.get("qualified_name") or ""].append(n["id"])
        self._edges = edges
        #: The files whose text holds a read call, and their functions whose
        #: lines name one.
        self.reading: list[str] = []
        self.walked: set[str] = set()
        for rel in sorted(self.symbols):
            try:
                text = (root / rel).read_bytes()
            except OSError:
                continue
            if self.reads.search(text):
                self.reading.append(rel)
                lines = text.split(b"\n")
                self.walked.update(
                    symbol for (start, end), named in self.symbols[rel].items()
                    if self.mentions.search(b"\n".join(lines[start - 1:end]))
                    for symbol, _ in named)
        self.callees: dict[tuple[str, int], set[str]] = defaultdict(set)
        self._indexed: set[str] = set()
        frontier = set(self.walked)
        for _ in range(MAX_DEPTH + 1):
            frontier = self._index(frontier)

    def _index(self, functions: set[str]) -> set[str]:
        """Index the resolved calls ``functions`` make; the callees not seen yet."""
        functions = functions - self._indexed
        self._indexed |= functions
        reached = set()
        if functions:
            for e in self._edges:
                meta = e.get("meta") or {}
                if (
                    e["src"] in functions and e.get("type") == "calls"
                    and e.get("is_resolved") and e["dst"] in self.path_of
                    and meta.get("resolution_quality") != "recovery"
                ):
                    for line in {e.get("line"), *(meta.get("call_lines") or ())}:
                        self.callees[(e["src"], line or 0)].add(e["dst"])
                    reached.add(e["dst"])
        return reached - self._indexed

    def functions(self, rel: str) -> dict[str, _Function]:
        """``symbol id -> function`` for one file, matched by exact span."""
        if rel in self._files:
            self._files[rel] = self._files.pop(rel)
        else:
            found: dict[str, _Function] = {}
            self._files[rel] = found
            if len(self._files) > MAX_FILES:
                del self._files[next(iter(self._files))]
            try:
                source = (self.root / rel).read_bytes()
            except OSError:
                return found
            tree = self._parser.parse(source)
            outer = _file_scope(tree.root_node, source)
            spans = self.symbols.get(rel, {})
            defined: dict[tuple[int, int], list[Any]] = defaultdict(list)
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "function_definition":
                    span = (node.start_point[0] + 1, node.end_point[0] + 1)
                    if span in spans and node.child_by_field_name("body") is not None:
                        defined[span].append(node)
                stack.extend(node.named_children)
            for span, nodes in defined.items():
                for symbol, node, shared in _pair_by_name(spans[span], nodes, source):
                    found[symbol] = _Function(
                        symbol, rel, source, node, outer, _class_aliases(node, source), shared)
        return self._files[rel]

    def facts(
        self, fn: _Function, depth: int, seed: Optional[int] = None, sized: bool = False,
    ) -> FunctionFacts:
        """Walk ``fn``: from its own reads, and from parameter ``seed`` if asked."""
        out = FunctionFacts(fn.symbol_id, fn.path)
        body = fn.node.child_by_field_name("body")
        if fn.shared:
            return self._not_walked(fn, "shares its lines with another function")
        if body.has_error:
            return self._not_walked(fn, "a parse error")
        params = _parameters(fn.node, fn.source)
        state = _State()
        if seed is not None:
            name, decl = params[seed]
            value = _Value(frozenset({Origin(
                -1, fn.node.start_point[0] + 1, name, "",
                self.rows.is_integral(decl.type_text), decl.limit)}))
            state.store(
                name, value.result() if self.rows.is_checked(decl.type_text) else value)
            if sized:
                state.sized = value.held

        def follow(
            line: int, name: str, count: int, index: int, was_sized: bool,
        ) -> Answer:
            callees, sure = self._callees_at(fn, line, name, count)
            changed = any(
                _parameters(c.node, c.source)[index][1].writes_back for c in callees)
            if len(callees) != 1 or not sure or depth <= 0:
                return Answer(bounds=changed)
            answer = self.ask(callees[0], index, was_sized, depth - 1)
            return answer._replace(bounds=answer.bounds or changed)

        walk = _Walk(self.rows, fn.source, out, dict(params), fn.outer, follow,
                     _owner(fn.symbol_id), {**fn.outer.aliases, **fn.aliases})
        try:
            walk._exit(walk.run(body, state))
        except RecursionError:
            # A generated expression nested past Python's stack.
            return self._not_walked(fn, "nested too deeply")
        except _TooMuchWork:
            return self._not_walked(fn, "too large")
        if out.uncovered:
            return self._not_walked(fn, out.uncovered)
        return out

    def _not_walked(self, fn: _Function, why: str) -> FunctionFacts:
        """No fact but where its reads are, textually (in every definition
        it may be, when it shares its lines)."""
        lines = set()
        for node in fn.shared or (fn.node,):
            body = node.child_by_field_name("body")
            text = fn.source[body.start_byte:body.end_byte]
            lines |= {body.start_point[0] + 1 + text.count(b"\n", 0, m.start())
                      for m in self.reads.finditer(text)}
        return FunctionFacts(fn.symbol_id, fn.path, uncovered=why, unread_lines=lines)

    def ask(self, fn: _Function, index: int, sized: bool, depth: int) -> Answer:
        """What ``fn`` does with its parameter ``index``."""
        key = (fn.symbol_id, index, sized, depth)
        if key not in self._asked:
            # Nobody looked yet: the answer a recursive question gets, and the
            # one that stays when the body cannot be walked.
            self._asked[key] = Answer()
            facts = self.facts(fn, depth, index, sized)
            if not facts.uncovered:
                self._asked[key] = Answer(
                    uses=tuple(sorted(u for u in facts.uses if u.origin.byte < 0)),
                    leaves=any(o.byte < 0 for o in facts.leaves),
                    bounds=all(any(o.byte < 0 for o in out) for out in facts.exits),
                )
        return self._asked[key]

    def _callees_at(
        self, fn: _Function, line: int, name: str, count: int,
    ) -> tuple[list[_Function], bool]:
        """The definitions a call may reach, and whether the first is sure."""
        self._index({fn.symbol_id})
        ids = {
            d for d in self.callees.get((fn.symbol_id, line), ())
            if _last(d.split(":")[3].replace("..", "::")) == name
        }
        if not ids:
            # ``out->Grow(n)`` where ``out`` is of the class's own ``T``, a
            # typedef of X that no call resolver followed: X::Grow.
            ids = {
                i for target in fn.aliases.values()
                for i in self.by_qualified.get(f"{target}::{name}", ())
                if fn.aliases.get(self._receiver_type(fn, line, name)) == target
            }
        found = [
            f for i in sorted(ids)
            if (f := self.functions(self.path_of[i]).get(i)) is not None
            and len(_parameters(f.node, f.source)) == count
        ]
        return found, len(ids) == 1

    def _receiver_type(self, fn: _Function, line: int, name: str) -> str:
        """The declared type of ``x`` in ``x->name(...)``, for a parameter.

        The line is cut from the function's own bytes: splitting the file
        would cost the whole file once per call followed this way."""
        own = fn.source[fn.node.start_byte:fn.node.end_byte].split(b"\n")
        at = line - fn.node.start_point[0] - 1
        text = own[at].decode("utf-8", errors="replace") if 0 <= at < len(own) else ""
        hit = re.search(rf"(\w+)\s*(?:->|\.)\s*{re.escape(name)}\s*\(", text)
        declared = dict(_parameters(fn.node, fn.source)).get(hit.group(1)) if hit else None
        return declared.type_text if declared is not None else ""


def analyze_value_flow(
    root: Path, nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]],
    rows: ValueFlowRows,
) -> ValueFlowResult:
    """Walk every C++ function of the map that holds one of the rows' reads."""
    repo = _Repo(root, nodes, edges, rows)
    facts: dict[str, FunctionFacts] = {}
    for rel in repo.reading:
        for symbol, fn in repo.functions(rel).items():
            if symbol not in repo.walked:
                continue
            found = repo.facts(fn, MAX_DEPTH)
            if found.read_lines or found.unread_lines:
                facts[symbol] = found
    return ValueFlowResult(rows, facts)


# --------------------------------------------------------------------------
# Into verify-claims
# --------------------------------------------------------------------------


#: ``analysis_method`` and ``confidence`` of a finding this walk made. Neither is
#: the ADR-0017 walk's ``ddg`` / ``precise``: that walk corroborates a call path,
#: this one follows the value, and says only that it found no check on the way.
CXX_VALUE_FLOW: Final = "cxx_value_flow"
FOLLOWED: Final = "followed"


def value_findings(result: ValueFlowResult) -> list["TaintFlowFinding"]:
    """One finding per read and use that was followed from one to the other.

    By the shortest route, where several lead there (a recursive callee).
    """
    from .taint import TaintFlowFinding

    def place(use: Use) -> tuple[Any, ...]:
        return (use.origin.byte, use.zone, use.path, use.line, use.role, use.text)

    out = []
    for symbol, facts in sorted(result.facts.items()):
        shortest: dict[tuple[Any, ...], Use] = {}
        for use in sorted(facts.uses, key=lambda u: (len(u.via), u.via)):
            shortest.setdefault(place(use), use)
        for _, use in sorted(shortest.items()):
            read = use.origin.callee
            module = next(
                (r.module for r in result.rows.sources
                 if any(read == n or read.endswith("::" + n) for n in r.names)), "")
            out.append(TaintFlowFinding(
                taint_label=result.rows.label,
                source_symbol=symbol,
                source_primitive=read,
                source_module=module,
                sink_symbol=use.symbol_id,
                sink_primitive=use.sink,
                sink_module=use.module,
                sink_zone=use.zone,
                sink_call_sites=((use.symbol_id, use.sink),),
                sanitized=False,
                confidence=FOLLOWED,
                analysis_method=CXX_VALUE_FLOW,
                path=[symbol, *(s for s, _ in use.via[1:]),
                      *([use.symbol_id] if use.via else [])],
                value_route=(
                    f"read at {facts.path}:{use.origin.line} {use.origin.text}",
                    *(f"passed at {at}" for _, at in use.via),
                    f"used as {use.role} at {use.path}:{use.line} {use.text}",
                ),
            ))
    return out


def value_escapes(result: ValueFlowResult) -> list["UnfollowedEscape"]:
    """The reads no clean verdict may rest on.

    An unchecked value that leaves the function holding the read, a function
    holding a read that was not walked, and a call with a read's name whose
    receiver the walk could not type: in each the absence of a finding says
    nothing.
    """
    from .taint import UnfollowedEscape

    out = []
    for symbol, facts in sorted(result.facts.items()):
        for origin in sorted(facts.leaves):
            out.append(UnfollowedEscape(
                result.rows.label, symbol, origin.callee, origin.line,
                "value_leaves_function"))
        if facts.uncovered:
            out.append(UnfollowedEscape(
                result.rows.label, symbol, f"not walked: {facts.uncovered}",
                min(facts.unread_lines), "unwalked_function"))
        else:
            out.extend(
                UnfollowedEscape(result.rows.label, symbol,
                                 "a read's name on a receiver of unknown type", line,
                                 "read_not_followed")
                for line in sorted(facts.unread_lines))
    return out


def arbitrate(
    findings: Sequence["TaintFlowFinding"], result: ValueFlowResult,
    edges: Sequence[dict[str, Any]], source_lines: Mapping[str, set[int]],
) -> list["TaintFlowFinding"]:
    """Drop the call-reachability flows the value walk contradicts.

    Reachability says "the function that reads also starts a call path to the
    sink". Where the walk saw every read of that function (``source_lines`` is
    what the structural arm matched there) the path must start at a call the
    value can enter:

    * in a zone the rows give argument positions for, a call that an UNCHECKED
      value enters as an argument or through memory the function does not own;
      a sink called by the function itself is the walk's own question.
    * in any other zone, a call the read's data enters checked or not, since a
      bounds check does not stop a value from being sent somewhere.

    What survives keeps its ``approximate`` label and a path that starts at
    such a call. A function the walk did not cover keeps its flows as they are
    (:func:`apply_value_flow` decides where they are shown).
    """
    from .taint import _edge_call_sites, _is_taint_call_edge

    decided = {f.source_symbol for f in findings if _decidable(f, result, source_lines)}
    if not decided:
        return list(findings)
    forward: dict[str, set[str]] = defaultdict(set)
    sites: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for e in edges:
        if _is_taint_call_edge(e):
            forward[e["src"]].add(e["dst"])
            if e["src"] in decided:
                sites[e["src"]][e["dst"]].extend(_edge_call_sites(e))
    zones = result.rows.zones()
    # One search per (reading function, kind of zone): ``enters`` depends on
    # nothing else, so the findings that share both share the routes.
    groups: dict[tuple[str, bool], list[int]] = defaultdict(list)
    for i, f in enumerate(findings):
        if _decidable(f, result, source_lines):
            groups[(f.source_symbol, f.sink_zone in zones)].append(i)
    settled: dict[int, Optional["TaintFlowFinding"]] = {}
    for (source, modelled), members in groups.items():
        facts = result.facts[source]
        enters = {
            dst for dst, lines in sites[source].items()
            if not lines or any(
                n in facts.opaque_lines or (
                    facts.carries.get(n, True) if modelled
                    else n in facts.carries_data or n not in facts.carries)
                for n in lines)
        }
        # A sink this function calls with a value of the read the walk does
        # not judge (not declared an integer): not settled, so not removed.
        unjudged = {
            dst for dst, lines in sites[source].items()
            if any(n in facts.unjudged_lines for n in lines)
        }
        parent = _routes(source, enters, forward, {
            caller for i in members for caller, _ in findings[i].sink_call_sites})
        for i in members:
            settled[i] = _settle(findings[i], parent, enters, modelled, unjudged)
    kept = []
    for i, f in enumerate(findings):
        found = settled[i] if i in settled else f
        if found is not None:
            kept.append(found)
    return kept


def _routes(
    start: str, enters: set[str], forward: Mapping[str, set[str]], wanted: set[str],
) -> dict[str, str]:
    """``callee -> caller`` from ``start`` through the calls in ``enters``,
    breadth first, so each node's chain back is a shortest one; it stops once
    every caller in ``wanted`` is reached, since nothing else is asked of it."""
    parent: dict[str, str] = dict.fromkeys(enters, start)
    missing = set(wanted) - parent.keys()
    queue = deque(sorted(enters))
    while queue and missing:
        node = queue.popleft()
        for nxt in sorted(forward.get(node, ())):
            if nxt not in parent and nxt != start:
                parent[nxt] = node
                queue.append(nxt)
                missing.discard(nxt)
    return parent


def _settle(
    f: "TaintFlowFinding", parent: Mapping[str, str], enters: set[str], modelled: bool,
    unjudged: set[str],
) -> Optional["TaintFlowFinding"]:
    """``f`` cut to the sink calls a route the value enters reaches, or None."""
    left = tuple(
        (caller, callee) for caller, callee in f.sink_call_sites
        if caller in parent or (
            caller == f.source_symbol and callee in enters
            and (not modelled or callee in unjudged))
    )
    if not left:
        return None
    path = [left[0][0]]
    while path[0] != f.source_symbol:
        path.insert(0, parent[path[0]])
    return dataclasses.replace(
        f, sink_call_sites=left, sink_symbol=left[0][1], path=path,
        sink_symbols=tuple(sorted({callee for _, callee in left})),
    )


def _decidable(
    f: "TaintFlowFinding", result: ValueFlowResult, source_lines: Mapping[str, set[int]],
) -> bool:
    """Did the walk see everything ``f``'s source function read?"""
    facts = result.facts.get(f.source_symbol)
    return (
        facts is not None and not facts.uncovered and not facts.unordered
        and not facts.unread_lines
        and f.analysis_method != CXX_VALUE_FLOW
        and f.taint_label == result.rows.label and not f.source_returned_by
        and source_lines.get(f.source_symbol, set()) <= facts.read_lines
    )


@dataclasses.dataclass
class ValueFlowReport:
    """What the walk did in one run, for the reader of its verdicts."""

    #: ``(label, zone)`` -> how a verdict on it is worded.
    wording: dict[tuple[str, str], ZoneWording] = dataclasses.field(default_factory=dict)
    #: One record per rows file, as ``--json`` emits it.
    runs: list[dict[str, Any]] = dataclasses.field(default_factory=list)

    def lines(self) -> list[str]:
        """The records as text. The coverage block above them speaks for the
        call-graph arm, which neither follows a C++ value nor adds a flow."""
        out = []
        for run in self.runs:
            out.append(
                f"C++ value flow ({run['label']}): {run['functions_walked']} function(s) that "
                f"read such a value were walked; {run['uses_found']} use(s) with no upper-bound "
                f"check found were added by following the value, and "
                f"{run['call_graph_flows_removed']} call-graph flow(s) it contradicts removed.")
            if run["not_walked"]:
                out.append(f"  NOT walked: {len(run['not_walked'])} function(s), "
                           "so nothing is said of the values they read:")
                out.extend(f"    {n['function']} ({n['reason']})" for n in run["not_walked"])
            if run["call_path_only"]:
                out.append(f"  By call path only: {len(run['call_path_only'])} function(s) that "
                           "read such a value also start a call path to a sink; whether the "
                           "value gets there was not established, and no verdict counts them:")
                out.extend(
                    f"    {c['function']} -> {', '.join(c['sinks'])}" for c in run["call_path_only"])
        return out


def apply_value_flow(
    root: Path, nodes: Sequence[Mapping[str, Any]], edges: list[dict[str, Any]],
    rowsets: Sequence[ValueFlowRows], findings: Sequence["TaintFlowFinding"],
    sources: list["TaintSource"], ambiguous: frozenset[str],
    escapes: list["UnfollowedEscape"], report: ValueFlowReport,
) -> list["TaintFlowFinding"]:
    """Run every rowset over the repository and settle ``findings`` with it.

    Returns the findings verify-claims should judge. In a zone the rows give
    positions for, those are the followed ones alone: a call path the walk
    could not settle answers another question, so it goes to ``report`` and to
    ``escapes``, which withholds a clean verdict, and not into one list with
    flows that were followed.
    """
    from .taint import UnfollowedEscape, _edge_call_sites, find_source_callers

    # The edges the call-graph arm walked for C++: every one with a C++ end. A
    # route that leaves C++ and comes back (cpp -> rust -> cpp) is in the
    # findings, so arbitration must see it too, or it removes a true flow.
    cpp_edges = [e for e in edges if e.get("src", "").startswith("cpp:")
                 or e.get("dst", "").startswith("cpp:")]
    out = list(findings)
    for rows in rowsets:
        result = analyze_value_flow(root, nodes, cpp_edges, rows)
        # Where the source calls are matters only in a function the walk holds
        # facts of, or one a finding starts from.
        asked = set(result.facts) | {f.source_symbol for f in out}
        theirs = [e for e in cpp_edges if e["src"] in asked]
        by_pair: dict[tuple[str, str], set[int]] = defaultdict(set)
        for e in theirs:
            by_pair[(e["src"], e.get("dst", ""))].update(_edge_call_sites(e))
        read_at: dict[str, set[int]] = defaultdict(set)
        labelled = [s for s in sources if s.taint_label == rows.label]
        for caller, callee, _row in find_source_callers(
            theirs, labelled, ambiguous, "cpp",
        ):
            read_at[caller] |= by_pair[(caller, callee)]
        kept = arbitrate(out, result, cpp_edges, read_at)
        wording = rows.wording()
        unsettled = [f for f in kept if (f.taint_label, f.sink_zone) in wording]
        followed = value_findings(result)
        report.wording.update(wording)
        report.runs.append({
            "label": rows.label,
            "functions_walked": sum(bool(f.read_lines) for f in result.facts.values()),
            "uses_found": len(followed),
            "call_graph_flows_removed": len(out) - len(kept),
            "not_walked": [
                {"function": symbol, "reason": f.uncovered}
                for symbol, f in sorted(result.facts.items()) if f.uncovered],
            "call_path_only": [
                {"function": f.source_symbol, "zone": f.sink_zone,
                 "sinks": list(f.sink_primitives), "path": list(f.path)} for f in unsettled],
        })
        escapes.extend(value_escapes(result))
        escapes.extend(
            UnfollowedEscape(rows.label, f.source_symbol, f.source_primitive,
                             min(read_at[f.source_symbol], default=0), "call_path_only")
            for f in unsettled)
        out = [f for f in kept if (f.taint_label, f.sink_zone) not in wording] + followed
    return out
