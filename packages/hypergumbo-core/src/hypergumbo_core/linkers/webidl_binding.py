# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: WebIDL members to the C++ methods Gecko's bindings call.

``foo.open(name)`` in a page runs ``Foo::Open`` in Gecko, and the
call is in generated code no checkout holds. The ``webidl`` analyzer works out,
by the generator's naming rules, which C++ class and method names each member
runs (``meta["idl"]``); this linker finds those methods:

    Foo.open --dispatches_to--> Foo::Open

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
- The lookup ends at the first class that declares the name; when only the
  declaration is in the run, nothing is linked.
- A method found, a lone one too, must be able to take the generated call. That
  passes a ``GlobalObject`` (a static member, and only that), a ``JSContext*``
  when one is wanted, one argument per IDL argument, a ``bool&`` for an unnamed
  getter or deleter, the result when it comes back through a parameter, and
  any of the subject principal, the ``CallerType`` and the ``ErrorResult``.
  Each argument must suit its parameter: a ``sequence<T>`` a ``Sequence<T>``, a
  string a string class, a union its ``XOrY`` class, an interface or dictionary
  no number and no string. Parameters left over must have defaults.
- When more than one signature is left, nothing is linked.
- A member declared in a test file links only to a class in a test file. One
  declared elsewhere (``dom/webidl/TestFunctions.webidl`` among them) takes a
  test file's class only when no other has the name.

Most members of a partial checkout stay without an edge, since their class is
elsewhere.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, NamedTuple, Optional

from ..ir import PASS_VERSION, AnalysisRun, Edge, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from ..paths import is_test_node
from ._cpp_classes import CppClasses, one_function
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

if TYPE_CHECKING:
    from ..ir import Symbol

PASS_ID = make_pass_id("webidl-binding-linker")

#: A C++ parameter type that is a number, a boolean, a string or a script value.
_PLAIN = re.compile(
    r"\b(?:bool|u?int(?:\d+_t)?|unsigned|long|short|char|size_t|float|double)\b|String\b|Value\b"
)
#: One that holds many of them, which no single value goes to.
_MANY = re.compile(r"\b(?:Sequence|Record)<")
_NUMBER = re.compile(r"\b(?:u?int(?:\d+_t)?|unsigned|long|short|char|size_t)\b")
#: IDL type to what its C++ parameter's type must contain.
_PARAMETER_TYPES: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (re.compile(r"sequence<.*"), re.compile(r"Sequence<")),
    (re.compile(r"record<.*"), re.compile(r"Record<")),
    (re.compile(r"(?:DOM|USV|UTF8|Byte)String"), re.compile(r"String|nsAtom")),
    (re.compile(r"\(.*\)"), re.compile(r"\w+Or\w+")),
    (re.compile(r"boolean"), re.compile(r"\bbool\b")),
    (re.compile(r"(?:unsigned )?(?:byte|octet|short|long|long long)"), _NUMBER),
    (re.compile(r"(?:unrestricted )?(?:float|double)"), re.compile(r"\b(?:float|double)\b")),
    (re.compile(r"any"), re.compile(r"Value\b")),
    (re.compile(r"object"), re.compile(r"Object\b")),
)
#: What the generated call passes after the result, last one last.
_TRAILING = re.compile(
    r"\b(?:ErrorResult|OOMReporter|CallerType|SystemCallerGuarantee|nsIPrincipal)\b"
)
#: What a getter may pass ahead of everything but the context: the reflector,
#: for a buffer it caches, or where to say that the cached array still holds.
_LEADING = re.compile(r"JS::Handle<JSObject\*>|bool\*")
#: The calls that also pass ``bool& aFound``, after the IDL arguments.
_FINDING = frozenset({"IndexedGetter", "NamedGetter", "IndexedDeleter", "NamedDeleter"})


def _facts(symbol: "Symbol") -> dict[str, list[object]]:
    """``meta["idl"]``, as the ``webidl`` analyzer wrote it."""
    return (symbol.meta or {}).get("idl") or {}


class _Call(NamedTuple):
    """One call the generated binding makes for a member."""

    #: Its possible names: two for a getter of a type no file declares.
    names: list[str]
    #: The IDL types of the arguments it passes, each as written and with its
    #: typedefs read through.
    types: list[tuple[str, str]]
    #: ``value``, ``out`` or ``unknown``: how the result comes back.
    result: str
    static: bool
    getter: bool


def _calls(member: "Symbol") -> Iterator[_Call]:
    """The calls of ``member``: one, or an attribute's getter and setter."""
    facts = _facts(member)
    resolved = [str(t) for t in facts.get("arg_types") or ()]
    parameters = (member.meta or {}).get("parameters") or ()
    types = [(t, t) for t in resolved] if member.kind == "attribute" else [
        # ``any... rest`` comes as one sequence.
        ("sequence<>",) * 2 if p.get("variadic") else (str(p.get("type")), t)
        for p, t in zip(parameters, resolved, strict=True)
    ]
    for at, names in enumerate(facts.get("calls") or ()):
        getter = member.kind == "attribute" and at == 0
        taken = [] if getter else types
        if names == ["LegacyCall"]:  # the ``this`` value comes first
            taken = [("any", "any"), *taken]
        yield _Call(
            list(names),  # type: ignore[call-overload]
            taken, str(facts["results"][at]), bool(facts.get("static")), getter,
        )


def _parameters(method: "Symbol") -> Optional[list[tuple[str, bool]]]:
    """The type, with its ``&`` and ``*``, of each C++ parameter and whether it
    has a default; ``None`` when they were not read."""
    entries = (method.meta or {}).get("parameters")
    if entries is None:
        return None
    return [
        (f"{e.get('type')}{e.get('declarator', '')}", bool(e.get("default"))) for e in entries
    ]


def _type_fits(
    idl_type: tuple[str, str], parameter: str, declared: frozenset[str],
) -> bool:
    """Can a C++ ``parameter`` take an argument of ``idl_type``?"""
    written, name = (spelled.rstrip("?") for spelled in idl_type)
    if written != name and re.search(rf"\b{re.escape(written)}\b", parameter):
        return True  # the C++ side has the typedef too
    for idl, cpp in _PARAMETER_TYPES:
        if idl.fullmatch(name):
            return cpp.search(parameter) is not None and (
                "<" in name or _MANY.search(parameter) is None
            )
    # An interface, a dictionary or an enum is a class; any other name may be
    # a typedef no file of the run holds.
    return name not in declared or _PLAIN.search(parameter) is None


def _is_out(parameter: str) -> bool:
    """Is it one a result can be written to?"""
    return "MutableHandle" in parameter or (
        parameter.endswith(("&", "*")) and not parameter.endswith("&&")
        and not parameter.startswith("const ")
    )


def _takes(method: "Symbol", call: _Call, declared: frozenset[str]) -> bool:
    """Can ``method`` be what ``call`` runs (module docstring)?"""
    found = _parameters(method)
    if found is None:
        return False
    if call.static != bool(found and "GlobalObject" in found[0][0]):
        return False
    found = found[call.static:]
    if found and "JSContext" in found[0][0]:
        found = found[1:]
    if call.getter and found and _LEADING.fullmatch(found[0][0]):
        found = found[1:]
    middle = call.types + ([("boolean", "boolean")] if call.names[0] in _FINDING else [])
    while True:
        rest = found[len(middle):]
        if len(found) >= len(middle) and all(
            _type_fits(idl, cpp, declared) for idl, (cpp, _) in zip(middle, found, strict=False)
        ) and (
            (call.result != "out" and all(default for _cpp, default in rest))
            or (call.result != "value" and len(rest) == 1 and _is_out(rest[0][0]))
        ):
            return True
        if not found or _TRAILING.search(found[-1][0]) is None:
            return False
        found = found[:-1]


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
    classes: CppClasses, cls: "Symbol", call: _Call, declared: frozenset[str],
) -> list["Symbol"]:
    """The method ``call`` runs on ``cls``."""
    found = [m for name in call.names if (m := classes.lookup(cls, name)) is not None]
    if len(found) != 1:
        return []
    methods = [m for m in found[0] if _takes(m, call, declared)]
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
    declared = frozenset(
        s.name for s in ctx.symbols
        if s.language == "webidl" and s.kind in ("interface", "struct", "enum")
    )
    edges: dict[tuple[str, str], Edge] = {}
    for member in members:
        container = classes.by_id[containers[member.id]]
        for native in _facts(container).get("native_types") or ():
            for cls in _native_classes(classes, str(native), member):
                for call in _calls(member):
                    for method in _called(classes, cls, call, declared):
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
