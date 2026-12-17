# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: WebIDL members to the C++ methods Gecko's bindings call.

``caches.open(name)`` in a page runs ``CacheStorage::Open`` in Gecko, and the
call is in generated code no checkout holds. The ``webidl`` analyzer works out,
by the generator's naming rules, which C++ class and method names each member
runs (``meta["idl"]``); this linker finds those methods:

    CacheStorage.open --dispatches_to--> CacheStorage::Open

How It Works
------------
For each member, for each class its container runs on (one for an interface,
the class of every including interface for a mixin), for each call it makes (an
attribute makes two, the getter and the setter), the method is looked up on the
class, then on its ancestors, as the generated ``self->Open(...)`` is.

- The class must have exactly the qualified name the binding uses. A name the
  tree holds in another namespace is another class.
- A getter whose IDL type no file declares is ``Foo`` or ``GetFoo``; it links
  only when the class has exactly one of the two.
- Of several overloads, those that can take the IDL arguments stay: a
  ``sequence<T>`` goes to a ``Sequence<T>`` parameter, a string to a string
  class, a union to its ``XOrY`` class, in order; a static member's method
  takes a ``GlobalObject`` first and an instance member's never does. When
  more than one signature is left, nothing is linked.
- A member declared in a test file links only to a class in a test file. One
  declared elsewhere (``dom/webidl/TestFunctions.webidl`` among them) takes a
  test file's class only when no other has the name.

Most members of a partial checkout stay without an edge, since their class is
elsewhere.
"""
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from ..ir import PASS_VERSION, AnalysisRun, Edge, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from ..paths import is_test_node
from ._cpp_classes import CppClasses, one_function
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

if TYPE_CHECKING:
    from ..ir import Symbol

PASS_ID = make_pass_id("webidl-binding-linker")

#: IDL type to what its C++ parameter's type must contain. A type that is not
#: here (an interface, a dictionary, an enum) says nothing.
_PARAMETER_TYPES: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (re.compile(r"sequence<.*"), re.compile(r"Sequence<")),
    (re.compile(r"(?:DOM|USV|UTF8|Byte)String"), re.compile(r"String")),
    (re.compile(r"\(.*\)"), re.compile(r"\w+Or\w+")),
    (re.compile(r"boolean"), re.compile(r"\bbool\b")),
    (re.compile(r"(?:unsigned )?(?:byte|octet|short|long|long long)"), re.compile(r"\bu?int\d+_t\b")),
    (re.compile(r"(?:unrestricted )?(?:float|double)"), re.compile(r"\b(?:float|double)\b")),
    (re.compile(r"any"), re.compile(r"\bValue\b")),
    (re.compile(r"object"), re.compile(r"\bJSObject\b")),
)


def _facts(symbol: "Symbol") -> dict[str, list[object]]:
    """``meta["idl"]``, as the ``webidl`` analyzer wrote it."""
    return (symbol.meta or {}).get("idl") or {}


def _takes(method: "Symbol", arg_types: list[object], static: bool) -> bool:
    """Can the C++ ``method`` be the one called with these IDL arguments?"""
    parameters = [
        str(p.get("type")) for p in (method.meta or {}).get("parameters") or ()
    ]
    if static != bool(parameters and "GlobalObject" in parameters[0]):
        return False
    at = 0
    for arg_type in arg_types:
        written = str(arg_type).rstrip("?")
        wanted = next((cpp for idl, cpp in _PARAMETER_TYPES if idl.fullmatch(written)), None)
        if wanted is None:
            continue
        while at < len(parameters) and not wanted.search(parameters[at]):
            at += 1
        if at == len(parameters):
            return False
        at += 1
    return True


def _native_classes(
    classes: CppClasses, native: str, member: "Symbol",
) -> list["Symbol"]:
    """The classes ``native`` is for ``member`` (module docstring)."""
    found = [c for c in classes.named(native) if c.qualified_name == native]
    in_test = [c for c in found if is_test_node(c.path, c.meta)]
    if is_test_node(member.path, member.meta):
        return in_test
    return [c for c in found if c not in in_test] or in_test


def _called(
    classes: CppClasses, cls: "Symbol", names: list[str], member: "Symbol",
) -> list["Symbol"]:
    """The method a call by one of ``names`` runs on ``cls``."""
    found = [methods for name in names if (methods := classes.members(cls, name))]
    if len(found) != 1:
        return []
    methods = found[0]
    if not one_function(methods):
        facts = _facts(member)
        arg_types, static = facts.get("arg_types") or [], bool(facts.get("static"))
        methods = [m for m in methods if _takes(m, arg_types, static)]
    return methods if one_function(methods) else []


@register_linker(
    "webidl-binding-linker",
    # After inheritance (15): a method may be a base class's.
    priority=20,
    description="Gecko WebIDL members to the C++ methods the generated bindings call",
    activation=LinkerActivation(language_pairs=[("webidl", "cpp")]),
    depends_on=[["webidl"], ["cpp"]],
)
def link_webidl_bindings(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    started = time.monotonic()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    classes = CppClasses(ctx)
    containers = {
        e.dst: e.src for e in ctx.edges
        if e.edge_type == "contains" and e.dst.startswith("webidl:")
    }
    members = [s for s in ctx.symbols if s.language == "webidl" and s.id in containers]
    edges: dict[tuple[str, str], Edge] = {}
    for member in members:
        container = classes.by_id[containers[member.id]]
        for native in _facts(container).get("native_types") or ():
            for cls in _native_classes(classes, str(native), member):
                for names in _facts(member).get("calls") or ():
                    for method in _called(classes, cls, [str(n) for n in names], member):  # type: ignore[attr-defined]
                        edges.setdefault((member.id, method.id), Edge.create(
                            src=member.id,
                            dst=method.id,
                            edge_type="dispatches_to",
                            evidence_type="naming_convention",
                            line=member.span.start_line if member.span else 0,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={"framework_dispatch": "webidl"},
                            derived_from=[container.id, member.id, cls.id, method.id],
                        ))
    run.duration_ms = int((time.monotonic() - started) * 1000)
    if not edges:
        run.silence_reason = silence_reason_for_candidates(members)
    return LinkerResult(symbols=[], edges=list(edges.values()), run=run)
