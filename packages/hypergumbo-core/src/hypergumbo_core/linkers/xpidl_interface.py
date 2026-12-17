# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: XPCOM interface members to the C++ methods implementing them.

``service->GetLogLevel(&level)`` and ``message.logLevel`` in script both call a
virtual method the header generated from ``nsIConsoleMessage.idl`` declares. A
class that derives from ``nsIConsoleMessage`` implements it, and the
declaration is the one place both sides meet:

    nsIConsoleMessage.logLevel --dispatches_to--> nsConsoleMessage::GetLogLevel

How It Works
------------
The ``xpidl`` analyzer gives each member the names of its C++ methods and how
many parameters each takes (``meta["idl"]``). The methods are virtual, so every
class deriving from the interface, directly or through another class or
interface, that has the method itself is an implementation and gets an edge. A
method the class has from a base that does not derive from the interface
overrides nothing.

- The parameter count must be the generated one. A class often has a
  convenience ``GetName()`` beside the ``GetName(nsAString&)`` that implements
  the interface.
- Two ``.idl`` files declaring one interface name link nothing.

For the ``NS_DECL_NSIFOO`` macros
---------------------------------
:func:`declared_methods` is the interface's C++ method list, the methods
``NS_DECL_NSIFOO`` declares in a class body. An interface's own members only,
as in the macro: a base interface has a macro of its own.

The C++ analyzer records the macro on the class as ``declares_interfaces``
(``cpp_xpcom``) but cannot name the methods: they come from the ``.idl``,
which another analyzer reads. Before linking, :func:`declare_interface_members`
gives each such class, for an interface whose ``.idl`` is in the run, the
facts the expansion's ``NS_IMETHOD Name(..) override;`` lines would give if
written by hand: each method name joins the class's ``virtual_members`` and
``override_members``, which ``type_hierarchy`` (priority 60, after this pass)
reads to let a call on the class dispatch to a subclass's override. An
interface with no ``.idl`` in the run, or one two files declare, adds nothing.
"""
from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Optional

from ..ir import PASS_VERSION, AnalysisRun, Edge, make_pass_id
from ..member_names import split_member_name
from ..pass_silence import silence_reason_for_candidates
from ._cpp_classes import CppClasses
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

if TYPE_CHECKING:
    from ..ir import Symbol

PASS_ID = make_pass_id("xpidl-interface-linker")


def declared_methods(
    symbols: Iterable["Symbol"],
) -> dict[str, list[tuple["Symbol", str, int]]]:
    """Interface name to ``(member symbol, C++ method name, parameter count)``
    of each method its generated class declares (module docstring).

    An interface declared by more than one file is left out.
    """
    found: dict[str, list[tuple[Symbol, str, int]]] = defaultdict(list)
    declared: dict[str, set[str]] = defaultdict(set)
    for symbol in symbols:
        if symbol.language != "xpidl":
            continue
        owner = split_member_name(symbol.name)[0]
        if owner is None:
            declared[symbol.name].add(symbol.id)
            continue
        facts = (symbol.meta or {}).get("idl") or {}
        for names, count in zip(
            facts.get("calls") or (), facts.get("argument_counts") or (), strict=True,
        ):
            found[owner].extend((symbol, name, count) for name in names)
    return {name: methods for name, methods in found.items() if len(declared[name]) == 1}


def declare_interface_members(
    symbols: Iterable["Symbol"],
    interfaces: dict[str, list[tuple["Symbol", str, int]]],
) -> int:
    """Give each C++ class whose ``declares_interfaces`` names one of
    ``interfaces`` (:func:`declared_methods`) that interface's method names as
    ``virtual_members`` and ``override_members`` (module docstring); the
    number of names added."""
    added = 0
    for symbol in symbols:
        meta = symbol.meta
        if symbol.language != "cpp" or not meta or not meta.get("declares_interfaces"):
            continue
        names = {
            native for interface in meta["declares_interfaces"]
            for _member, native, _count in interfaces.get(interface, ())
        }
        for key in ("virtual_members", "override_members"):
            before = set(meta.get(key) or ())
            if names - before:
                added += len(names - before)
                meta[key] = sorted(before | names)
    return added


@register_linker(
    "xpidl-interface-linker",
    # After inheritance (15), whose edges say which class derives from what.
    priority=20,
    description="Gecko XPIDL interface members to the C++ methods implementing them",
    # ``xpidl`` has no file pattern in the taxonomy (``*.idl`` is shared), so
    # no language pair can name it; with no xpidl symbol the pass is a no-op.
    activation=LinkerActivation(always=True),
    depends_on=[["xpidl"], ["cpp"]],
)
def link_xpidl_interfaces(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    started = time.monotonic()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    interfaces = declared_methods(ctx.symbols)
    edges: dict[tuple[str, str], Edge] = {}
    if interfaces:
        declare_interface_members(ctx.symbols, interfaces)
        classes = CppClasses(ctx)

        def interface_named(written: str, _cls: "Symbol") -> Optional[str]:
            name = written.removeprefix("::")
            return name if name in interfaces else None

        for name, implementers in classes.deriving(interface_named).items():
            for member, native, count in interfaces[name]:
                for cls, via in implementers:
                    for method in classes.method(cls, native, count, virtual=True):
                        edges.setdefault((member.id, method.id), Edge.create(
                            src=member.id,
                            dst=method.id,
                            edge_type="dispatches_to",
                            evidence_type="naming_convention",
                            line=member.span.start_line if member.span else 0,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={"framework_dispatch": "xpidl"},
                            derived_from=[member.id, method.id, cls.id, *via],
                        ))
    run.duration_ms = int((time.monotonic() - started) * 1000)
    if not edges:
        run.silence_reason = silence_reason_for_candidates(interfaces)
    return LinkerResult(symbols=[], edges=list(edges.values()), run=run)
