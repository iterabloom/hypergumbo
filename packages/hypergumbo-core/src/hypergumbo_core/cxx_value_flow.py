# SPDX-License-Identifier: AGPL-3.0-or-later
"""Value flow inside C++ functions: a read's OUT-ARGUMENT to a dangerous use.

``verify-claims --taint-overlay gecko_ipc`` asks whether a value read from an
IPC message becomes the length of a raw copy, the size of an allocation, the
index of a raw array or an operand of pointer arithmetic with nothing checking
it on the way. Call-graph reachability cannot answer that: it says only that
one function calls both a read and a copy, and reports a copy that runs before
the read.

WHY NOT THE ADR-0017 WALK. C++ bodies parse into nearly C's nodes and C's
def/use extractor runs on them, but :func:`taint.propagate_taint_ddg` is built
on facts this question does not have or needs more of:

* ``ReadParam(reader, &len)`` defines ``len``. The C extractor records a use of
  it and no definition, so the walk never starts (C has the same gap for
  ``read(fd, buf, n)``).
* a use on the sink's LINE counts as reaching it. Here the argument position is
  the point: ``memcpy(&len, src, 4)`` is not a copy of length ``len``.
* nothing there knows what a check is.
* registering C++ there would change every claim on every C++ repository.

How It Works
------------
One structured walk per function body, over the syntax tree. The state maps a
MEMORY PATH (``len``, ``aResult*.mSize``) to the reads whose value it holds.
An assignment moves the set, arithmetic unions it, a branch splits the state
and the arms join. A condition is evaluated for BOTH outcomes (``&&``, ``||``
and ``!`` included), and on the outcome where a comparison bounds a value from
above that read is dropped from every path at once, so a check of ``total``
also clears the ``len`` it was computed from.

WHAT COUNTS AS A CHECK, deliberately wide, because a wrong report costs more
than a missing one: an upper-bounding or equality comparison on the surviving
branch, with any other operand; a predicate the value is passed to
(``IsLegalValue(v)``) on both branches; an asserting macro of the rows; ``%``
and ``&`` by a trusted operand; ``min``; a ``switch`` on it; a ``CheckedInt``
(its ``value()`` is the result of a call, and no call's result carries the
value). NOT a check: the read's own success test, ``v != 0``, ``MOZ_ASSERT``
(absent from release builds), and ``i < count`` for ``count``.

A value handed to a call that sizes storage (``buf.SetLength(len)``) is still
unchecked, but the buffer used next may be exactly that long, so from there on
only an allocation is reported, not a copy, an index or pointer arithmetic.

CALLEES. A value passed as an argument is followed into the callee's parameter
when the map resolved that call, up to :data:`MAX_DEPTH` calls.

WHAT IT DOES NOT SEE, and then either says nothing or leaves the structural
answer alone: a value stored in a member or returned and used by another
function, a loop bounded by the value that indexes with its counter, aliases
through references, a function with a parse error or a ``goto``.
:class:`FunctionFacts` carries which of these applied, and :func:`arbitrate`
uses it. One source of a WRONG report is known: two branches on the same
condition are joined in between, so a check under the first ``if (has)`` does
not count under the second.
"""
from __future__ import annotations

import dataclasses
import functools
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

from .yaml_catalogs import read_catalogue_yaml

if TYPE_CHECKING:
    from .taint import TaintFlowFinding, TaintSource, UnfollowedEscape

_VALUE_FLOW_DIR = Path(__file__).parent / "taint_value_flow"

#: How many calls a value is followed through.
MAX_DEPTH = 3

#: A loop body is walked until its entry state stops growing. Origins only
#: accumulate at a join, so this bound is a guard, not a tuning knob.
_MAX_LOOP_PASSES = 8

_INTEGRAL = re.compile(
    r"^(?:(?:unsigned|signed|long|short|int|char|const|volatile|constexpr)\s*)+$"
    r"|^(?:const\s+)?(?:std::|mozilla::)?(?:u?int(?:8|16|32|64|ptr|max)_t|s?size_t|ptrdiff_t|off_t"
    r"|u?int(?:8|16|32|64)|PR(?:Ui|I)nt(?:8|16|32|64)|PRSize|DWORD|UINT|SIZE_T|ULONG)(?:\s+const)?$"
)
_COMPARISONS = frozenset({"<", "<=", ">", ">=", "==", "!="})
_CASTS = frozenset({"static_cast", "reinterpret_cast", "const_cast", "dynamic_cast",
                    "bit_cast", "AssertedCast", "move", "forward"})
#: Accessors of the optional or result a read returned.
_UNWRAPS = frozenset({"value", "ref", "get", "unwrap", "extract", "TakeMaybe"})
#: Operators whose result is bounded when the OTHER operand is trusted.
_MASKS = frozenset({"%", "&"})


class Origin(NamedTuple):
    """One read (or one parameter, when a callee is asked about itself)."""

    byte: int
    line: int
    text: str
    callee: str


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
    #: Lines of the read calls the walk saw.
    read_lines: set[int] = dataclasses.field(default_factory=set)
    #: call line -> may an UNCHECKED value read before it enter that call, as
    #: an argument or through memory the function does not own.
    carries: dict[int, bool] = dataclasses.field(default_factory=dict)
    #: Lines of the calls a read's data may enter in any form, checked or not.
    carries_data: set[int] = dataclasses.field(default_factory=set)
    #: Where the rows' read names occur in a body that was not walked.
    unread_lines: set[int] = dataclasses.field(default_factory=set)
    uses: set[Use] = dataclasses.field(default_factory=set)
    #: Reads whose value left the function by memory it does not own, by
    #: return or into a call that was not followed, with nothing bounding it.
    leaves: set[Origin] = dataclasses.field(default_factory=set)


@dataclasses.dataclass(frozen=True)
class CallRow:
    """One source or sink row of a value-flow file."""

    names: frozenset[str]
    receivers: frozenset[str]
    module: str
    out_argument: int = 0
    zone: str = ""
    arguments: tuple[tuple[int, str], ...] = ()


@dataclasses.dataclass(frozen=True)
class ValueFlowRows:
    """One ``taint_value_flow/<overlay>.yaml``, parsed."""

    label: str
    sources: tuple[CallRow, ...]
    sinks: tuple[CallRow, ...]
    constructs: Mapping[str, str]
    asserts: frozenset[str]
    debug_only: re.Pattern[str]
    wrappers: frozenset[str]
    no_return: frozenset[str]
    bounding: frozenset[str]
    sizing: re.Pattern[str]
    checking: re.Pattern[str]

    def zones(self) -> frozenset[str]:
        """Every sink zone a claim may name because these rows are loaded."""
        return frozenset(r.zone for r in self.sinks) | frozenset(self.constructs.values())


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
        )

    return ValueFlowRows(
        label=data["taint_label"],
        sources=tuple(call_row(e) for e in data["sources"]),
        sinks=tuple(call_row(e) for e in data["sinks"]),
        constructs=dict(data["constructs"]),
        asserts=frozenset(data["asserts"]),
        debug_only=re.compile(data["debug_only_name"]),
        wrappers=frozenset(data["condition_wrappers"]),
        no_return=frozenset(data["no_return"]),
        bounding=frozenset(data["bounding"]),
        sizing=re.compile(data["sizing_name"]),
        checking=re.compile(data["checking_name"]),
    )


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

Origins = frozenset[Origin]
_NONE: Origins = frozenset()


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

    def any(self) -> Origins:
        """The origins a check of this value would bound."""
        return self.held | self.derived

    def data(self) -> Origins:
        """The origins whose data is in this value in any form."""
        return self.held | self.derived | self.checked

    def result(self) -> "_Value":
        """What a computation on this value yields that is not the value."""
        return _Value(_NONE, self.any(), self.checked)

    def __or__(self, other: Any) -> "_Value":
        return _Value(self.held | other.held, self.derived | other.derived,
                      self.checked | other.checked)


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
    dead: bool = False

    def copy(self) -> "_State":
        return _State(dict(self.paths), self.sized, self.away, self.gone, self.dead)

    def drop(self, origins: Origins) -> None:
        """``origins`` are bounded here: no path carries them unchecked."""
        if origins:
            self.paths = {
                p: _Value(v.held - origins, v.derived - origins,
                          v.checked | (v.any() & origins))
                for p, v in self.paths.items()
            }
            self.away -= origins

    def store(self, path: str, value: _Value) -> None:
        """Overwrite ``path`` and everything under it."""
        for old in [p for p in self.paths if _under(p, path)]:
            del self.paths[old]
        if value.data():
            self.paths[path] = value

    def load(self, path: str) -> _Value:
        """What ``path`` holds, or the object it is a part of."""
        out = _CLEAN
        for p, v in self.paths.items():
            if _under(path, p):
                out |= v
        return out


def _under(path: str, root: str) -> bool:
    return path == root or (path.startswith(root) and path[len(root)] in ".*")


def _join(a: _State, b: _State) -> _State:
    if a.dead or b.dead:
        return (b if a.dead else a).copy()
    paths = dict(a.paths)
    for p, v in b.paths.items():
        paths[p] = paths.get(p, _CLEAN) | v
    return _State(paths, a.sized | b.sized, a.away | b.away, a.gone | b.gone)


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

    @property
    def integral(self) -> bool:
        return bool(_INTEGRAL.match(self.type_text))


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


def _declarator(node: Any, type_text: str, source: bytes) -> Optional[tuple[str, _Declared]]:
    """``(name, declaration)`` of one declarator, or None (a function's)."""
    raw = indirect = False
    while node is not None and node.type not in ("identifier", "field_identifier"):
        if node.type in ("pointer_declarator", "array_declarator"):
            raw = True
            indirect = indirect or node.type == "pointer_declarator"
        elif node.type == "reference_declarator":
            indirect = True
        elif node.type not in ("init_declarator", "parenthesized_declarator"):
            return None
        node = node.child_by_field_name("declarator") or next(
            (c for c in node.named_children
             if c.type.endswith("declarator") or c.type == "identifier"), None)
    if node is None:
        return None  # pragma: no cover - a declarator ends in its name
    return _text(node, source), _Declared(type_text, raw, indirect)


def _declarations(node: Any, source: bytes) -> list[tuple[str, _Declared]]:
    """The names a ``declaration`` / ``parameter_declaration`` declares."""
    type_node = node.child_by_field_name("type")
    type_text = " ".join(_text(type_node, source).split()) if type_node else ""
    found = []
    for i, child in enumerate(node.children):
        if node.field_name_for_child(i) == "declarator":
            hit = _declarator(child, type_text, source)
            if hit is not None:
                found.append(hit)
    return found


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
            out.extend(_declarations(p, source)[:1] or [("", _Declared("", False, False))])
    return out


def _last(name: str) -> str:
    """``mozilla::ipc::MessageReader`` -> ``MessageReader``."""
    return re.sub(r"<.*", "", name, flags=re.S).replace("const", "").strip(" *&").rsplit("::", 1)[-1].strip()


# --------------------------------------------------------------------------
# The walk
# --------------------------------------------------------------------------

#: What a callee does with one parameter: the uses, and whether the value also
#: leaves it. ``None`` when the callee is not known or was not walked.
Answer = Optional[tuple[list[Use], bool]]

#: ``(call line, callee name, argument count, argument index, was it handed to a
#: sizing call) -> Answer``: how the walk asks about a callee's parameter.
Follow = Callable[[int, str, int, int, bool], Answer]


class _Walk:
    """One function body, walked once per entry state.

    A handler is found by the node's type: ``_s_<type>`` for a statement
    (:meth:`run`), ``_e_<type>`` for an expression (:meth:`value`). A type with
    neither is evaluated child by child.
    """

    def __init__(
        self, rows: ValueFlowRows, source: bytes, facts: FunctionFacts,
        declared: Mapping[str, _Declared], outer: Mapping[str, _Declared],
        follow: Follow, owner: str = "",
    ) -> None:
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

    # -- statements ---------------------------------------------------------

    def run(self, node: Any, st: _State) -> _State:
        """The state after ``node``; ``dead`` when control does not pass it."""
        if st.dead:
            return st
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
        before = dict(self.locals)
        st = self._seq(node.named_children, st)
        self._close(before, st)
        return st

    def _close(self, before: dict[str, _Declared], st: _State) -> None:
        """End a scope: a name it declared (or shadowed) holds nothing more."""
        for name, decl in self.locals.items():
            if before.get(name) is not decl:
                st.store(name, _CLEAN)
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
        names = dict(_declarations(node, self.source))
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
            hit = _declarator(child, "", self.source)
            if hit is None:
                continue
            name = hit[0]
            decl = names.get(name) or _Declared(
                _text(node.child_by_field_name("type"), self.source), False, False)
            self.locals[name] = decl
            if "Checked" in decl.type_text:
                value = value.result()
            elif not (decl.integral or decl.type_text == "auto"):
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
        before = dict(self.locals)
        if init is not None:
            st = self.run(init, st)
        st = self._loop(node, st, test_first=True)
        self._close(before, st)
        return st

    def _s_for_range_loop(self, node: Any, st: _State) -> _State:
        self.value(node.child_by_field_name("right"), st)
        before = dict(self.locals)
        for name, decl in _declarations(node, self.source):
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
        self._close(before, out)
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
        self.facts.leaves |= st.away
        return _State(dead=True)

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
            passed = self._passed(node, st)
            value = self.value(node, st)
            reads = self._row(self.rows.sources, name, qualified, receiver) is not None
            if not reads and not self.rows.sizing.search(name):
                # ``IsLegalValue(v)``: which answer means "good" is not known.
                st.drop(passed | value.derived)
            return st.copy(), st.copy()
        value = self.value(node, st)
        st.drop(value.derived)
        no = st.copy()
        no.drop(value.held)  # false is zero
        return st.copy(), no

    def _passed(self, call: Any, st: _State) -> Origins:
        """Origins handed to ``call`` by value (its sinks are not re-run)."""
        probe = _Walk(self.rows, self.source, FunctionFacts("", ""), self.locals,
                      self.outer, lambda *_: None, self.owner)
        out = _NONE
        args = call.child_by_field_name("arguments")
        for arg in args.named_children if args is not None else ():
            out |= probe.value(arg, st.copy()).any()
        return out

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
            elif node.type == "call_expression" and self._callee(node)[0] in _CASTS:
                args = node.child_by_field_name("arguments").named_children
                if len(args) != 1:
                    return node
                node = args[0]
            else:
                return node

    def _root(self, path: str) -> str:
        return re.split(r"[.*]", path, maxsplit=1)[0]

    def _is_own(self, path: str) -> bool:
        """Memory only this function names: a by-value local or parameter."""
        decl = self.locals.get(self._root(path))
        if decl is None:
            return False
        return not decl.indirect or (path == self._root(path) and decl.raw)

    def _declared(self, name: str) -> Optional[_Declared]:
        return self.locals.get(name) or self.outer.get(name)

    def _is_raw(self, node: Any) -> bool:
        """Is ``node`` a name DECLARED as a raw array or pointer?"""
        node = self._uncast(node)
        if node.type != "identifier":
            return False
        decl = self._declared(_text(node, self.source))
        return decl is not None and decl.raw

    def _built_from(self, value: _Value, st: _State) -> _Value:
        """An object constructed from the value: ``std::vector<char> v(len)``,
        ``Span s(p, len)``. Its members hold it, and it may be that long."""
        self._leave(value, st)
        st.sized |= value.held
        return value.result()

    def _leave(self, value: _Value, st: _State) -> None:
        held = value.held
        st.gone |= value.data()
        st.away |= held
        self.facts.leaves |= held

    def _report(
        self, held: Origins, st: _State, zone: str, sink: str, module: str,
        role: str, node: Any,
    ) -> None:
        if zone != self.rows.constructs["array_new"]:
            held = held - st.sized
        for origin in held:
            self.facts.uses.add(Use(
                origin, zone, sink, module, role, self.facts.path,
                node.start_point[0] + 1, _short(node, self.source),
                self.facts.symbol_id, (),
            ))

    def value(self, node: Any, st: _State) -> _Value:
        """Evaluate ``node`` in order, updating ``st``; what its value holds."""
        handler: Optional[Callable[[Any, _State], _Value]] = getattr(
            self, f"_e_{node.type}", None)
        if handler is not None:
            return handler(node, st)
        path = self.path_of(node)
        if path is not None:
            if node.type in ("field_expression", "pointer_expression"):
                self.value(node.child_by_field_name("argument"), st)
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
        mentioned = _CLEAN
        for path, value in list(st.paths.items()):
            if re.search(rf"\b{re.escape(self._root(path))}\b", _text(node, self.source)):
                mentioned |= value
        self._leave(mentioned, st)
        for path, value in list(st.paths.items()):
            if value.held & mentioned.held:
                st.paths[path] = value._replace(held=value.held - mentioned.held)
        seen = len(self.facts.read_lines)
        saved, self.locals = self.locals, {**self.locals, **dict(
            _parameters(node, self.source))}
        breaks, self.breaks = self.breaks, []
        continues, self.continues = self.continues, []
        self.run(body, _State())
        self.locals, self.breaks, self.continues = saved, breaks, continues
        if len(self.facts.read_lines) > seen:
            self.facts.uncovered = self.facts.uncovered or "a read inside a lambda"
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
            tested = _NONE
            for v in st.paths.values():
                tested |= v.any() - (_load_all(yes) & _load_all(no))
            self._become(st, _join(yes, no))
            # ``bool ok = len <= kMax;``: testing ``ok`` later tests ``len``.
            return _Value(_NONE, tested)
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        a, b = self.value(left, st), self.value(right, st)
        if op in ("+", "-"):
            for base, other in ((left, b), (right, a)):
                if other.held and self._is_raw(base):
                    self._report(other.held, st, self.rows.constructs["pointer_arithmetic"],
                                 "pointer arithmetic", "", "offset", node)
                    return (a | b).result()
        if op in _MASKS and not (a.any() and b.any()):
            return (a | b).result()
        return a | b

    def _e_assignment_expression(self, node: Any, st: _State) -> _Value:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        op = self._operator(node)
        value = self._initial(right, st)
        old = self.value(left, st) if op != "=" or self.path_of(left) is None else _CLEAN
        if op in ("+=", "-=") and value.held and self._is_raw(left):
            self._report(value.held, st, self.rows.constructs["pointer_arithmetic"],
                         "pointer arithmetic", "", "offset", node)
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
        if decl is not None and "Checked" in decl.type_text:
            value = value.result()
        st.store(path, value)
        if value.data() and not self._is_own(path):
            self._leave(value, st)
        return value

    def _e_subscript_expression(self, node: Any, st: _State) -> _Value:
        base = node.child_by_field_name("argument")
        element = self.value(base, st)
        indices = node.child_by_field_name("indices") or node.child_by_field_name("index")
        children = indices.named_children if indices.type == "subscript_argument_list" else [indices]
        for index in children:
            at = self.value(index, st)
            element |= at
            # An enumerator's deserializer checks it, so only a value DECLARED
            # an integer indexes as one.
            held = frozenset(o for o in at.held if not o.callee.endswith("?"))
            if held and self._is_raw(base):
                self._report(held, st, self.rows.constructs["raw_index"],
                             "raw array index", "", "index", node)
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
                         "element count", node)
            st.sized |= held
        return _CLEAN

    def _e_initializer_list(self, node: Any, st: _State) -> _Value:
        return self._initial(node, st)

    def _e_compound_literal_expression(self, node: Any, st: _State) -> _Value:
        value = self._initial(node.child_by_field_name("value"), st)
        type_node = node.child_by_field_name("type")
        if _INTEGRAL.match(_text(type_node, self.source)):
            return value
        if "Checked" in _text(type_node, self.source):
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
                    # ``ReadUInt32(iter, &n)`` in a method of Message itself.
                    if self.owner in row.receivers:
                        return row
                    continue
                path = self.path_of(receiver)
                decl = self.locals.get(path or "")
                if decl is not None and _last(decl.type_text) in row.receivers:
                    return row
            elif receiver is None and any(
                (qualified == n or qualified.endswith("::" + n)) for n in row.names
            ):
                return row
        return None

    def _e_call_expression(self, node: Any, st: _State) -> _Value:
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
            return _CLEAN
        if name in _CASTS or _INTEGRAL.match(qualified):
            values = [self.value(a, st) for a in args]
            return values[0] if len(values) == 1 else _CLEAN
        if name in rows.asserts and args:
            passing, _ = self.branch(args[0], st)
            self._become(st, passing)
            return _CLEAN
        if name in rows.wrappers and args:
            return self.value(args[0], st)
        row = self._row(rows.sources, name, qualified, receiver)
        if row is not None:
            return self._read(node, row, qualified, args, st)
        values = [self.value(a, st) for a in args]
        if receiver is not None and not args and name in _UNWRAPS:
            # ``*elt`` spelled as a call, on what a read returned. A
            # CheckedInt holds nothing here, so its ``value()`` yields nothing.
            return base
        if name in rows.no_return:
            st.dead = True
            return _CLEAN
        passed = functools.reduce(_Value.__or__, values, _CLEAN)
        if name in rows.bounding:
            if all(v.any() for v in values):
                return passed
            return passed.result()
        # ``Send(&len)``: the callee can read it there, or bound it in place.
        targets = [
            path for a in map(self._uncast, args)
            if a.type == "pointer_expression" and self._operator(a) == "&"
            and (path := self.path_of(a.child_by_field_name("argument"))) is not None
        ]
        self._carry(line, functools.reduce(
            _Value.__or__, map(st.load, targets), passed | base), st)
        sink = self._row(rows.sinks, name, qualified, receiver)
        if sink is not None:
            for index, role in sink.arguments:
                if index < len(values):
                    self._report(values[index].held, st, sink.zone, qualified,
                                 sink.module, role, node)
        sizing = bool(rows.sizing.search(name))
        if sink is None:
            self._enter(node, name, args, values, st)
            if not sizing and rows.checking.search(name):
                st.drop(passed.any())
        for path in targets if sink is None else ():
            st.store(path, _CLEAN)
        if sizing:
            st.sized |= passed.any()
            return _CLEAN
        return (passed | base).result()

    def _carry(self, line: int, enters: _Value, st: _State) -> None:
        self.facts.carries[line] = self.facts.carries.get(line, False) or bool(
            enters.held or st.away)
        if enters.data() or st.gone:
            self.facts.carries_data.add(line)

    def _enter(
        self, node: Any, name: str, args: list[Any], values: list[_Value], st: _State,
    ) -> None:
        """Follow the arguments that hold a read into the callee's parameters."""
        line = node.start_point[0] + 1
        for index, value in enumerate(values):
            for origin in value.held:
                answer = self.follow(line, name, len(args), index, origin in st.sized)
                uses, leaves = answer if answer is not None else ([], True)
                if leaves:
                    self.facts.leaves.add(origin)
                here = (self.facts.symbol_id, f"{self.facts.path}:{line}")
                self.facts.uses.update(
                    use._replace(origin=origin, via=(here, *use.via)) for use in uses)

    def _read(
        self, node: Any, row: CallRow, qualified: str, args: list[Any], st: _State,
    ) -> _Value:
        """A read: its out-argument holds the value, or its result does.

        ``auto n = ReadParam<uint32_t>(reader)`` names the type and fills
        nothing; a call with fewer arguments than the row's fill is that form.
        """
        line = node.start_point[0] + 1
        returned = re.search(r"\bRead\w*\s*<(.*)>$", _text(
            node.child_by_field_name("function"), self.source), re.S)
        out = None if returned or not args else args[row.out_argument]
        enters = _CLEAN
        for arg in args:
            if arg != out:
                enters |= self.value(arg, st)
        self.facts.read_lines.add(line)
        self._carry(line, enters, st)
        if out is None:
            kind = "" if returned and _INTEGRAL.match(returned.group(1).strip()) else "?"
            return _Value(frozenset({Origin(
                node.start_byte, line, _short(node, self.source), qualified + kind)}))
        path = self.pointee_of(out)
        if path is None:
            # ``ReadParam(r, &v[i])``, ``ReadParam(r, p->get())``: what is
            # filled has no name the walk could follow.
            self.value(out, st)
            self._leave(_Value(frozenset({Origin(
                node.start_byte, line, _short(node, self.source), qualified)})), st)
            return _CLEAN
        decl = self.locals.get(self._root(path))
        direct = path.rstrip("*") == self._root(path)
        kind = ""
        if direct and decl is not None:
            if _last(decl.type_text) in ("bool", "nsresult", "float", "double"):
                # No length or index, but still the read's data.
                flag = _Value(checked=frozenset({Origin(
                    node.start_byte, line, _short(node, self.source), qualified)}))
                st.store(path, flag)
                if not self._is_own(path):
                    self._leave(flag, st)
                return _CLEAN
            kind = "" if decl.integral else "?"
        else:
            kind = "?"
        # A trailing ``?`` records that the value was not declared an integer.
        origin = Origin(node.start_byte, line, _short(node, self.source), qualified + kind)
        st.store(path, _Value(frozenset({origin})))
        if not self._is_own(path):
            self._leave(_Value(frozenset({origin})), st)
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
    outer: Mapping[str, _Declared]
    #: The enclosing class's ``typedef X paramType;`` / ``using paramType = X;``.
    aliases: Mapping[str, str]


def _owner(symbol_id: str) -> str:
    """``Message`` for ``cpp:a.cc:1-9:IPC..Message..Consume:method``."""
    scopes = symbol_id.split(":")[3].split("..")
    return _last(scopes[-2]) if len(scopes) > 1 else ""


class ValueFlowResult(NamedTuple):
    """What :func:`analyze_value_flow` established, for :func:`arbitrate`."""

    rows: ValueFlowRows
    facts: dict[str, FunctionFacts]


def _file_scope(root: Any, source: bytes) -> dict[str, _Declared]:
    """The variables declared outside any function or class of one file."""
    out: dict[str, _Declared] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "declaration":
            out.update(_declarations(node, source))
        elif node.type in (
            "translation_unit", "namespace_definition", "declaration_list",
            "linkage_specification", "preproc_if", "preproc_ifdef", "preproc_else",
        ):
            stack.extend(node.named_children)
    return out


def _class_aliases(function: Any, source: bytes) -> dict[str, str]:
    """``paramType -> mozilla::ipc::ByteBuf`` in the classes around a function."""
    out: dict[str, str] = {}
    node = function.parent
    while node is not None:
        if node.type == "field_declaration_list":
            for child in node.named_children:
                if child.type == "type_definition":
                    target = child.child_by_field_name("type")
                    name = child.child_by_field_name("declarator")
                elif child.type == "alias_declaration":
                    target = child.child_by_field_name("type")
                    name = child.child_by_field_name("name")
                else:
                    continue
                if target is not None and name is not None:
                    out.setdefault(_text(name, source), _text(target, source))
        node = node.parent
    return out


class _Repo:
    """Parses the C++ files asked for, once each, and finds callees in the map."""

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
        self._files: dict[str, dict[str, _Function]] = {}
        self._asked: dict[tuple[str, int, bool], Answer] = {}
        #: path -> (start line, end line) -> symbol id
        self.symbols: dict[str, dict[tuple[int, int], str]] = defaultdict(dict)
        self.path_of: dict[str, str] = {}
        self.by_qualified: dict[str, list[str]] = defaultdict(list)
        for n in nodes:
            if n.get("language") == "cpp" and n.get("kind") in ("function", "method"):
                span = n.get("span") or {}
                key = (span.get("start_line", 0), span.get("end_line", 0))
                self.symbols[n["path"]][key] = n["id"]
                self.path_of[n["id"]] = n["path"]
                self.by_qualified[n.get("qualified_name") or ""].append(n["id"])
        self.callees: dict[tuple[str, int], set[str]] = defaultdict(set)
        for e in edges:
            meta = e.get("meta") or {}
            if (
                e.get("type") == "calls" and e.get("is_resolved")
                and e["dst"] in self.path_of and e["src"] in self.path_of
                and meta.get("resolution_quality") != "recovery"
            ):
                for line in {e.get("line"), *(meta.get("call_lines") or ())}:
                    self.callees[(e["src"], line or 0)].add(e["dst"])

    def functions(self, rel: str) -> dict[str, _Function]:
        """``symbol id -> function`` for one file, matched by exact span."""
        if rel not in self._files:
            found: dict[str, _Function] = {}
            self._files[rel] = found
            try:
                source = (self.root / rel).read_bytes()
            except OSError:
                return found
            tree = self._parser.parse(source)
            outer = _file_scope(tree.root_node, source)
            spans = self.symbols.get(rel, {})
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "function_definition":
                    symbol = spans.get((node.start_point[0] + 1, node.end_point[0] + 1))
                    if symbol is not None and node.child_by_field_name("body") is not None:
                        found[symbol] = _Function(
                            symbol, rel, source, node, outer, _class_aliases(node, source))
                stack.extend(node.named_children)
        return self._files[rel]

    def facts(
        self, fn: _Function, depth: int, seed: Optional[int] = None, sized: bool = False,
    ) -> FunctionFacts:
        """Walk ``fn``: from its own reads, and from parameter ``seed`` if asked."""
        out = FunctionFacts(fn.symbol_id, fn.path)
        body = fn.node.child_by_field_name("body")
        if body.has_error:
            out.uncovered = "a parse error"
            text = fn.source[body.start_byte:body.end_byte]
            out.unread_lines = {
                body.start_point[0] + 1 + text.count(b"\n", 0, m.start())
                for m in self.reads.finditer(text)}
            return out
        params = _parameters(fn.node, fn.source)
        state = _State()
        if seed is not None:
            name, decl = params[seed]
            kind = "" if decl.integral else "?"
            origin = Origin(-1, fn.node.start_point[0] + 1, name, "parameter" + kind)
            value = _Value(frozenset({origin}))
            state.store(name, value.result() if "Checked" in decl.type_text else value)
            if sized:
                state.sized = value.held

        def follow(
            line: int, name: str, count: int, index: int, was_sized: bool,
        ) -> Answer:
            callee = self._callee_at(fn, line, name, count)
            if callee is None or depth <= 0:
                return None
            return self.ask(callee, index, was_sized, depth - 1)

        walk = _Walk(self.rows, fn.source, out, dict(params), fn.outer, follow, _owner(fn.symbol_id))
        try:
            end = walk.run(body, state)
        except RecursionError:
            # A generated expression nested past Python's stack.
            out.uncovered = "nested too deeply"
            return out
        if not end.dead:
            out.leaves |= end.away
        return out

    def ask(self, fn: _Function, index: int, sized: bool, depth: int) -> Answer:
        """What ``fn`` does with its parameter ``index``."""
        key = (fn.symbol_id, index, sized)
        if key not in self._asked:
            self._asked[key] = None  # a recursive question has no answer yet
            facts = self.facts(fn, depth, index, sized)
            if not facts.uncovered:
                self._asked[key] = (
                    sorted(u for u in facts.uses if u.origin.byte < 0),
                    any(o.byte < 0 for o in facts.leaves),
                )
        return self._asked[key]

    def _callee_at(
        self, fn: _Function, line: int, name: str, count: int,
    ) -> Optional[_Function]:
        """The one definition a call reaches, or None: never a guess."""
        ids = {
            d for d in self.callees.get((fn.symbol_id, line), ())
            if _last(d.split(":")[3].replace("..", "::")) == name
        }
        if not ids:
            # ``aResult->Allocate(n)`` in ``ParamTraits<T>``, whose
            # ``paramType`` is a typedef of T no call resolver followed.
            ids = {
                i for target in fn.aliases.values()
                for i in self.by_qualified.get(f"{target}::{name}", ())
                if fn.aliases.get(self._receiver_type(fn, line, name)) == target
            }
        found = [
            f for i in ids if (f := self.functions(self.path_of[i]).get(i)) is not None
            and len(_parameters(f.node, f.source)) == count
        ]
        return found[0] if len(ids) == 1 and len(found) == 1 else None

    def _receiver_type(self, fn: _Function, line: int, name: str) -> str:
        """The declared type of ``x`` in ``x->name(...)``, for a parameter."""
        text = fn.source.split(b"\n")[line - 1].decode("utf-8", errors="replace")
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
    for rel in sorted(repo.symbols):
        path = root / rel
        if not path.is_file() or not repo.reads.search(path.read_bytes()):
            continue
        for symbol, fn in repo.functions(rel).items():
            found = repo.facts(fn, MAX_DEPTH)
            if found.read_lines or found.unread_lines:
                facts[symbol] = found
    return ValueFlowResult(rows, facts)


# --------------------------------------------------------------------------
# Into verify-claims
# --------------------------------------------------------------------------


def value_findings(result: ValueFlowResult) -> list["TaintFlowFinding"]:
    """One ``precise`` finding per read and use: the pair was followed."""
    from .taint import WALK_VERDICT_REACHED, TaintFlowFinding

    out = []
    for symbol, facts in sorted(result.facts.items()):
        for use in sorted(facts.uses):
            read = use.origin.callee.rstrip("?")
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
                confidence="precise",
                analysis_method="ddg",
                walk_verdict=WALK_VERDICT_REACHED,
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

    An unchecked value that leaves the function holding the read, and a
    function holding a read that was not walked: in both the absence of a
    finding says nothing.
    """
    from .taint import UnfollowedEscape

    out = []
    for symbol, facts in sorted(result.facts.items()):
        for origin in sorted(facts.leaves):
            out.append(UnfollowedEscape(
                result.rows.label, symbol, origin.callee.rstrip("?"), origin.line,
                "value_leaves_function"))
        if facts.uncovered and (facts.read_lines or facts.unread_lines):
            out.append(UnfollowedEscape(
                result.rows.label, symbol, f"not walked: {facts.uncovered}",
                min(facts.read_lines or facts.unread_lines), "unwalked_function"))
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
    such a call. A function the walk did not cover keeps its flows as they are.
    """
    from .taint import _edge_call_sites, _is_taint_call_edge

    if not any(_decidable(f, result, source_lines) for f in findings):
        return list(findings)
    forward: dict[str, set[str]] = defaultdict(set)
    sites: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for e in edges:
        if _is_taint_call_edge(e):
            forward[e["src"]].add(e["dst"])
            sites[e["src"]][e["dst"]].extend(_edge_call_sites(e))
    zones = result.rows.zones()
    kept = []
    for f in findings:
        if not _decidable(f, result, source_lines):
            kept.append(f)
            continue
        facts = result.facts[f.source_symbol]
        modelled = f.sink_zone in zones
        enters = {
            dst for dst, lines in sites[f.source_symbol].items()
            if not lines or any(
                facts.carries.get(n, True) if modelled
                else n in facts.carries_data or n not in facts.carries
                for n in lines)
        }
        parent: dict[str, str] = dict.fromkeys(enters, f.source_symbol)
        queue = sorted(enters)
        while queue:
            for nxt in sorted(forward.get(queue[0], ())):
                if nxt not in parent and nxt != f.source_symbol:
                    parent[nxt] = queue[0]
                    queue.append(nxt)
            queue.pop(0)
        left = tuple(
            (caller, callee) for caller, callee in f.sink_call_sites
            if caller in parent or (
                caller == f.source_symbol and callee in enters and not modelled)
        )
        if not left:
            continue
        path = [left[0][0]]
        while path[0] != f.source_symbol:
            path.insert(0, parent[path[0]])
        kept.append(dataclasses.replace(
            f, sink_call_sites=left, sink_symbol=left[0][1], path=path,
            sink_symbols=tuple(sorted({callee for _, callee in left})),
        ))
    return kept


def _decidable(
    f: "TaintFlowFinding", result: ValueFlowResult, source_lines: Mapping[str, set[int]],
) -> bool:
    """Did the walk see everything ``f``'s source function read?"""
    facts = result.facts.get(f.source_symbol)
    return (
        facts is not None and not facts.uncovered and f.analysis_method != "ddg"
        and f.taint_label == result.rows.label and not f.source_returned_by
        and source_lines.get(f.source_symbol, set()) <= facts.read_lines
    )


def summary_line(result: ValueFlowResult, removed: int) -> str:
    """What was walked and what was not, for the run's text output.

    The coverage block above it speaks for the ADR-0017 walk, which adds no
    flow and does not run on C++; this walk both adds and removes.
    """
    reads = [f for f in result.facts.values() if f.read_lines]
    missed = sorted(
        f"{f.path} ({f.uncovered})" for f in result.facts.values()
        if f.uncovered and (f.read_lines or f.unread_lines))
    line = (
        f"C++ value flow ({result.rows.label}): {len(reads)} function(s) that read "
        f"such a value walked, {sum(len(f.uses) for f in reads)} unchecked use(s) found "
        f"by following the value, {removed} call-reachability flow(s) it contradicts removed"
    )
    return line + (
        f"; NOT walked: {len(missed)} ({'; '.join(missed[:3])})" if missed else "")


def apply_value_flow(
    root: Path, nodes: Sequence[Mapping[str, Any]], edges: list[dict[str, Any]],
    rowsets: Sequence[ValueFlowRows], findings: Sequence["TaintFlowFinding"],
    sources: list["TaintSource"], ambiguous: frozenset[str],
    escapes: list["UnfollowedEscape"], lines: list[str],
) -> list["TaintFlowFinding"]:
    """Run every rowset over the repository and settle ``findings`` with it.

    Returns the findings verify-claims should judge; appends to ``escapes``
    what withholds a clean verdict and to ``lines`` what to tell the reader.
    """
    from .taint import _edge_call_sites, find_source_callers

    cpp_edges = [e for e in edges if e.get("src", "").startswith("cpp:")]
    by_pair: dict[tuple[str, str], set[int]] = defaultdict(set)
    for e in cpp_edges:
        by_pair[(e["src"], e.get("dst", ""))].update(_edge_call_sites(e))
    out = list(findings)
    for rows in rowsets:
        result = analyze_value_flow(root, nodes, cpp_edges, rows)
        read_at: dict[str, set[int]] = defaultdict(set)
        labelled = [s for s in sources if s.taint_label == rows.label]
        for caller, callee, _row in find_source_callers(
            cpp_edges, labelled, ambiguous, "cpp",
        ):
            read_at[caller] |= by_pair[(caller, callee)]
        kept = arbitrate(out, result, cpp_edges, read_at)
        lines.append(summary_line(result, len(out) - len(kept)))
        out = kept + value_findings(result)
        escapes.extend(value_escapes(result))
    return out
