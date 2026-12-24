# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the proposal could not see: unresolved calls and unrecorded uses.

A split is only as safe as the links it was cut along, and two kinds of use
never became links (ADR-0068 ruling 4).

KIND 1, CALLS THE RUN SAW BUT DID NOT BIND. An edge of the call family
(``calls``, ``instantiates``) with ``is_resolved: false`` leaving one of the
file's units. Its callee's short name (``meta.callee_name`` or
``dst_ref.name``, cut after the last ``.``, ``::`` or ``#``) is matched
against the names of the file's own nodes. A match is a CANDIDATE, never a
link: the analyzer declined to choose, and choosing here would be the guess
ADR-0064 rules out (``super().x()`` and a method of the same name in a base
class elsewhere look the same by name). A call is ``may_cross`` when a
candidate sits in another part than the caller, which is the case a reader
should check before moving either. A node whose lines lie inside a function
or method (a nested function, a class defined in a function and its methods)
is no candidate: no call from outside that function can reach it, and a call
elsewhere to another ``helper`` or ``read_text`` would name it by accident. A
method of a top-level type stays one. An edge marked ``meta.superseded_by`` is
the twin a second resolver pass leaves beside a resolved edge; it is skipped
and counted.

WHAT THE SURVEY ALREADY SAYS OF THE TARGET. "Not resolved" covers two things:
a call the run could tie to nothing, and a call it tied to a symbol outside
the repository (``errors.New`` ends at ``go:errors:0-0:New:external_symbol``).
Three fields of the edge say what the call is on: ``dst_ref.module_path``
(the module or type the target belongs to), ``meta.receiver_type_hint`` (the
receiver's type) and ``meta.qualifier`` (what was written before the name).
When one is present, a candidate stays only if the field's last name is the
candidate's own name, its owning type, or the file's own module; a word
that names no module (``self``, ``Self``, ``this``, ``cls``, ``super``,
``crate``) rules nothing out. A call left with no candidate is counted
(``tied_elsewhere_by_the_survey``) and not listed. On the third trial 651 of
the 1,268 calls listed on 256 files were such (``errors.New`` as naming the
file's ``New``), 504 of the 857 flagged as possibly crossing. A receiver
typed as a base type declared elsewhere rules out an override in this file:
that is the cost, and the count says how many calls were set aside.
``meta.stdlib_member_name`` only says the name is also a standard one, and
rules nothing out.

KIND 2, USES NO EDGE RECORDS. Getattr dispatch, a table of callbacks, a
string handed to a registry, a read of a module-level variable (outside
Python): none of these is an edge, so the graph cannot count them. From the
file's text, a unit is ``mentioned_without_link`` when its name (3 characters
or more) appears as a word outside the unit's own lines and no same-file link
points into it. A mention is not a use (a comment, a docstring, a local of the
same name), so this is a list to read, never a link. The first line of
another definition with the same name is that definition, not a mention
(viper.go: the method ``Viper.OnConfigChange`` was the one "mention" of the
function ``OnConfigChange``). Lines that open with a comment marker (``//``, ``#``, ``*``, ``/*``, ``--``) are skipped, since a doc
comment above a definition names it; a Python docstring is not skipped. Each language's known
gaps are stated beside it (:data:`LIMITS`), from the per-language audit in
ADR-0068 section 7.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from pathlib import PurePosixPath

from ..member_names import member_owner, member_short_name
from .graph import CALLABLE_KINDS, Link
from .units import FileUnits, span_of, strictly_inside

#: Edge types whose unresolved form names a callee.
CALL_FAMILY: frozenset[str] = frozenset({"calls", "instantiates"})

#: Shortest name worth looking for in the text; shorter ones match everywhere.
MIN_NAME_CHARS = 3

#: A line opening with one of these is a comment, and its mentions are skipped.
COMMENT_OPENERS: tuple[str, ...] = ("//", "#", "*", "/*", "--")

#: What each analyzer is known not to record, as ADR-0068 section 7 measured.
LIMITS: dict[str, list[str]] = {
    "python": ["getattr dispatch and calls through dicts of functions are not edges",
               "a name used only in an annotation is not always an edge"],
    "rust": ["reads of statics and constants are rarely edges",
             "methods are units of their own (no impl node holds them)"],
    "cpp": ["out-of-line methods have no same-file link to a class declared in a header",
            "reads of globals are rarely edges"],
    "c": ["a global variable has a node only when it is a table that holds functions, and "
          "then on its first line: an initialiser's lines are outside every definition",
          "#include is not an edge"],
    "java": ["reads of fields are rarely edges"],
    "typescript": ["reads of module-level variables are rarely edges"],
    "javascript": ["reads of module-level variables are rarely edges",
                   "a cycle's cost is given for ES modules: in a CommonJS file (require, "
                   "module.exports) a module caught in a cycle is handed the other's exports "
                   "half filled"],
    "go": ["const declarations have no node", "reads of package variables are rarely edges"],
    "csharp": ["#if blocks inside a method can end a type's span early",
               "reads of fields are rarely edges"],
    "php": ["reads of properties are rarely edges"],
}
_DEFAULT_LIMITS = ["no audit of this language's analyzer for split-suggest yet"]


def short_name(name: str) -> str:
    """The last segment of a dotted or scoped callee name."""
    return member_short_name(name)


def _callee(edge: Mapping[str, Any]) -> str:
    meta = edge.get("meta") or {}
    name = meta.get("callee_name") if isinstance(meta, Mapping) else None
    if not isinstance(name, str) or not name:
        ref = edge.get("dst_ref") or {}
        name = ref.get("name") if isinstance(ref, Mapping) else None
    return name if isinstance(name, str) else ""


#: Words before a name that point at this file's own code, or at none.
_NO_OTHER_MODULE: frozenset[str] = frozenset({"self", "Self", "this", "cls", "super", "crate"})


def _last_name(dotted: str) -> str:
    """The last name of a module path, a type or a qualifier, type arguments
    and a package's directories aside (``log/slog.Logger`` -> ``Logger``)."""
    return member_short_name(dotted.split("<", 1)[0].rsplit("/", 1)[-1])


def _target(edge: Mapping[str, Any]) -> str | None:
    """What the survey says the call is on (module docstring), if it says."""
    ref = edge.get("dst_ref")
    meta = edge.get("meta")
    for said in ((ref or {}).get("module_path") if isinstance(ref, Mapping) else None,
                 *((meta.get("receiver_type_hint"), meta.get("qualifier"))
                   if isinstance(meta, Mapping) else ())):
        if isinstance(said, str) and said:
            return _last_name(said)
    return None


def _fits(target: str, name: str, path: str) -> bool:
    """Whether a definition called ``name`` in file ``path`` can be what a call
    on ``target`` reaches."""
    owner = member_owner(name)
    return (target in _NO_OTHER_MODULE or target == member_short_name(name)
            or (owner is not None and target == _last_name(owner))
            or target == PurePosixPath(path).stem)


def inside_a_callable(nodes: Sequence[Mapping[str, Any]], fu: FileUnits) -> set[str]:
    """Ids of the file's nodes whose lines lie inside a function or method."""
    spans = {
        str(n.get("id")): (span, n.get("kind")) for n in nodes
        if str(n.get("id")) in fu.unit_of and (span := span_of(n)) is not None
    }
    holders = [span for span, kind in spans.values() if kind in CALLABLE_KINDS]
    return {node_id for node_id, (span, _) in spans.items()
            if any(strictly_inside(span, holder) for holder in holders)}


def unresolved_calls(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]],
    fu: FileUnits, part_of: Mapping[str, str],
) -> dict[str, Any]:
    """Kind 1: the file's unresolved calls, and those naming a definition here."""
    names: dict[str, set[tuple[str, str]]] = {}
    unreachable = inside_a_callable(nodes, fu)
    for n in nodes:
        unit = fu.unit_of.get(str(n.get("id")))
        name = n.get("name")
        if unit is not None and isinstance(name, str) and str(n.get("id")) not in unreachable:
            names.setdefault(short_name(name), set()).add((name, unit))
    total = superseded = elsewhere = 0
    calls: list[dict[str, Any]] = []
    for edge in edges:
        if edge.get("type") not in CALL_FAMILY or edge.get("is_resolved") is not False:
            continue
        caller = fu.unit_of.get(str(edge.get("src")))
        if caller is None:
            continue
        meta = edge.get("meta") or {}
        if isinstance(meta, Mapping) and meta.get("superseded_by"):
            superseded += 1
            continue
        total += 1
        callee = _callee(edge)
        named = {(name, unit) for name, unit in names.get(short_name(callee), set())
                 if unit != caller}
        if not named:
            continue
        target = _target(edge)
        candidates = sorted({unit for name, unit in named
                             if target is None or _fits(target, name, fu.path)})
        if not candidates:
            elsewhere += 1
            continue
        line = edge.get("line")
        calls.append({
            "caller_unit": caller, "line": line if isinstance(line, int) else None,
            "callee": callee, "candidates": candidates,
            "may_cross": any(part_of[c] != part_of[caller] for c in candidates),
        })
    calls.sort(key=lambda c: (c["caller_unit"], c["line"] or 0, c["callee"]))
    return {
        "unresolved_calls": total,
        "superseded_skipped": superseded,
        "naming_a_definition_here": len(calls),
        "tied_elsewhere_by_the_survey": elsewhere,
        "may_cross": sum(1 for c in calls if c["may_cross"]),
        "calls": calls,
    }


def mentioned_without_link(
    fu: FileUnits, links: Sequence[Link], source: str | None,
) -> dict[str, Any]:
    """Kind 2: units named in the file's text outside their own lines, with no link in."""
    limits = LIMITS.get(fu.language or "", _DEFAULT_LIMITS)
    if source is None:
        return {"checked": False, "reason": "the file could not be read", "units": [],
                "limits": limits}
    lines = source.split("\n")
    linked = {link.dst_unit for link in links}
    starts: dict[str, set[int]] = {}
    for unit in fu.units:
        starts.setdefault(short_name(unit.name), set()).add(unit.start_line)
    found: list[dict[str, Any]] = []
    for unit in fu.units:
        name = short_name(unit.name)
        if unit.id in linked or len(name) < MIN_NAME_CHARS:
            continue
        word = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
        hits = [i + 1 for i, text in enumerate(lines)
                if not unit.start_line <= i + 1 <= unit.end_line
                and i + 1 not in starts[name]
                and not text.lstrip().startswith(COMMENT_OPENERS) and word.search(text)]
        if hits:
            found.append({"unit": unit.id, "name": unit.name, "lines": hits[:10],
                          "mentions": len(hits)})
    return {"checked": True, "units": found, "limits": limits}
