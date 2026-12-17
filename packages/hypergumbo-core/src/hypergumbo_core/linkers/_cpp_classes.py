# SPDX-License-Identifier: AGPL-3.0-or-later
"""C++ classes as the interface-definition linkers look them up.

Gecko's IPDL, WebIDL and XPIDL declarations are compiled to C++ that calls
hand-written classes by a documented naming rule. Their linkers
(``ipdl_actor`` and its siblings) ask the same four questions of the C++ side,
answered here once:

- which classes derive from a generated base (:meth:`CppClasses.deriving`),
- which class a written name means (:meth:`CppClasses.named`),
- which method a class answers a name with (:meth:`CppClasses.method`), and
- which of the classes of one name the code generated from a declaration
  calls: a test file's double is the class of a test file's declaration
  (:func:`built_with`).

Every answer is the strict one, because an edge built on a guess is worse than
none: a name two unrelated classes answer to names neither, an inheritance edge
the inheritance linker itself marked a guess (``disambiguation_fallback``) is
not walked, and a method is a class's own only when its qualified name agrees.
A lookup stops at the first class that DECLARES the name, as C++'s does: when
the definition is in a file the run lacks (one directory analyzed alone), the
answer is nothing and not the method of an ancestor. What a class declares is
its ``virtual_members`` / ``static_members`` / ``declared_members``, and the
methods of each interface an ``NS_DECL_NSIFOO`` macro in its body stands for; a
class with such a macro for an interface no ``.idl`` of the run declares may
declare any name, so nothing is looked up past it.

One index for the three linkers
-------------------------------
:class:`CppClasses` reads every symbol and inheritance edge of the map, and the
three linkers run together in one priority group. :func:`cpp_classes` builds it
once per group (``registry.GroupIndexes``, dropped with the group) and hands
the same one to each. Which linker builds it is a matter of thread timing, so
what it holds must not depend on what a linker of the group writes: the
``xpidl`` linker adds the methods of each ``NS_DECL_NSIFOO`` to the class's
``virtual_members`` (``declare_interface_members``). The index reads no member
list when it is built, and :meth:`CppClasses._declares` already counts every
method of a macro's interface as declared, so the names that write adds are
names it counts either way.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING, Optional

from ..member_names import member_short_name, split_member_name
from ..overload_arity import arity_bounds
from ..paths import is_test_node
from ._transitive_bases import (
    build_inheritance_edge_index,
    collect_transitive_base_origins,
)
from .type_hierarchy import build_method_index

if TYPE_CHECKING:
    from ..ir import Symbol
    from .registry import LinkerContext

#: Templates that hold or point at ONE object of their argument's type: a call
#: through one runs that type's method. Mozilla's and the standard library's.
_POINTER_TEMPLATE = re.compile(
    r"(?:const\s+)?(?:\w+::)*(?:RefPtr|nsRefPtr|nsCOMPtr|StaticRefPtr|SafeRefPtr|WeakPtr|"
    r"ThreadSafeWeakPtr|nsMainThreadPtrHandle|already_AddRefed|NotNull|UniquePtr|"
    r"StaticAutoPtr|unique_ptr|shared_ptr)\s*<(?P<held>.+)>\s*[*&]*",
    re.DOTALL,
)
#: How the C++ analyzer names a file's unnamed namespace. A member defined
#: outside its class (``Starter::RecvInit`` under ``using namespace ipc``) is
#: filed there when the class is not in the file; the class, found by name,
#: says where the member really is.
_ANONYMOUS = re.compile(r"\(anonymous namespace of [^)]*\)::")
_TEMPLATE_ARGUMENTS = re.compile(r"<.*>", re.DOTALL)


def pointed_class(written: str) -> str:
    """The class name a written C++ receiver type points at.

    ``RefPtr<dom::FooChild>`` and ``const dom::FooChild*`` are both
    ``dom::FooChild``; the template arguments of the class itself are
    dropped.
    """
    while (match := _POINTER_TEMPLATE.fullmatch(written.strip())) is not None:
        written = match["held"]
    bare = _TEMPLATE_ARGUMENTS.sub("", written).replace("*", "").replace("&", "")
    words = [w for w in bare.split() if w not in ("const", "class", "struct")]
    return words[-1].removeprefix("::") if words else ""


def body_declares(cls: "Symbol", name: str) -> bool:
    """Whether the body of the C++ class ``cls`` declares a member function
    ``name``, or a keyword on it, as the analyzer recorded (``meta``): such a
    name hides a base's, with its definition in the run or not."""
    meta = cls.meta or {}
    return any(
        name in (meta.get(key) or ())
        for key in ("virtual_members", "static_members", "declared_members")
    )


def declared_member_names(cls: "Symbol") -> frozenset[str]:
    """Every name :func:`body_declares` answers yes for, as one set: a caller
    that asks of one class for many names makes it once and asks the set."""
    meta = cls.meta or {}
    return frozenset(
        name
        for key in ("virtual_members", "static_members", "declared_members")
        for name in meta.get(key) or ()
    )


def names_fit(declared: str, written: str) -> bool:
    """Can ``written`` name the class declared as ``declared``? One of the two
    ends with the other on a ``::`` boundary."""
    return f"::{declared}".endswith(f"::{written}") or f"::{written}".endswith(f"::{declared}")


def built_with(found: list["Symbol"], declaration: "Symbol") -> list["Symbol"]:
    """Of the classes ``found`` for an interface definition's ``declaration``,
    those the code generated from it calls.

    A declaration in a test file is built with the tests and calls a test
    file's class only. Any other calls a class outside the test files, and a
    test file's (a double of the same name) only when no other has the name:
    a partial checkout may hold the double alone.
    """
    in_test = [is_test_node(c.path, c.meta) for c in found]
    if is_test_node(declaration.path, declaration.meta):
        return [c for c, test in zip(found, in_test, strict=True) if test]
    return [c for c, test in zip(found, in_test, strict=True) if not test] or found


def cpp_classes(ctx: "LinkerContext") -> "CppClasses":
    """The :class:`CppClasses` of ``ctx``: the one its priority group shares,
    or, for a context made outside a group, a new one (module docstring)."""
    if ctx.group_indexes is None:
        return CppClasses(ctx)
    return ctx.group_indexes.get("cpp_classes", lambda: CppClasses(ctx))


class CppClasses:
    """The C++ classes of one run (module docstring)."""

    def __init__(self, ctx: "LinkerContext") -> None:
        self.by_id: dict[str, Symbol] = {s.id: s for s in ctx.symbols}
        self.classes: list[Symbol] = [
            s for s in ctx.symbols
            if s.language == "cpp" and s.kind in ("class", "struct")
            and "generated_from" not in (s.meta or {})
        ]
        self._by_name: dict[str, list[Symbol]] = defaultdict(list)
        for cls in self.classes:
            self._by_name[member_short_name(cls.name)].append(cls)
        self._parents = build_inheritance_edge_index([
            e for e in ctx.edges if not (e.meta or {}).get("disambiguation_fallback")
        ])
        index = build_method_index(
            [s for s in ctx.symbols if s.language == "cpp"],
            {name: [c.id for c in found] for name, found in self._by_name.items()},
            {c.id: c for c in self.classes},
        )
        self._methods: dict[tuple[str, str], list[Symbol]] = {}
        for short, found in index.methods_by_short_name.items():
            for class_id, method in found:
                if "deleted" in method.modifiers:  # declared, and never run
                    continue
                owner = _ANONYMOUS.sub("", method.qualified_name or "").rpartition("::")[0]
                if names_fit(self.by_id[class_id].qualified_name or "", owner):
                    self._methods.setdefault((class_id, short), []).append(method)

        #: XPIDL interface -> the C++ methods its ``NS_DECL_`` macro declares.
        self._interfaces: defaultdict[str, set[str]] = defaultdict(set)
        for symbol in ctx.symbols:
            if symbol.language == "xpidl":
                interface, member = split_member_name(symbol.name)
                calls = ((symbol.meta or {}).get("idl") or {}).get("calls") or ()
                self._interfaces[interface or member].update(n for names in calls for n in names)

    def _declares(self, class_id: str, name: str) -> bool:
        """May the body of the class declare ``name`` (module docstring)?"""
        meta = self.by_id[class_id].meta or {}
        return body_declares(self.by_id[class_id], name) or any(
            interface not in self._interfaces or name in self._interfaces[interface]
            for interface in meta.get("declares_interfaces") or ()
        )

    def bases(self, cls: "Symbol") -> list[tuple[str, tuple[str, ...]]]:
        """Every base name ``cls`` reaches, with the records that led to it."""
        return collect_transitive_base_origins(cls, self.by_id, self._parents)

    def deriving(
        self, meant: Callable[[str, "Symbol"], Optional[str]],
    ) -> dict[str, list[tuple["Symbol", tuple[str, ...]]]]:
        """The classes under each generated base.

        ``meant(written_base, cls)`` is the caller's reading of one written
        base name: the key of the generated base it means, or ``None``.
        """
        found: dict[str, list[tuple[Symbol, tuple[str, ...]]]] = defaultdict(list)
        for cls in self.classes:
            seen: set[str] = set()
            for written, via in self.bases(cls):
                key = meant(written, cls)
                if key is not None and key not in seen:
                    seen.add(key)
                    found[key].append((cls, via))
        return found

    def named(self, written: str, *, within: str = "") -> list["Symbol"]:
        """The classes ``written`` may mean in scope ``within``.

        Several unrelated classes may share the last name; those whose
        qualified name fits what is written stay, and of them the one the
        innermost enclosing scope of ``within`` declares, as C++ looks a name
        up.
        """
        fits = [
            c for c in self._by_name.get(member_short_name(written), ())
            if names_fit(c.qualified_name or "", written)
        ]
        scope = within
        while len(fits) > 1 and scope:
            scope = scope.rpartition("::")[0]
            here = [
                c for c in fits
                if c.qualified_name == (f"{scope}::{written}" if scope else written)
            ]
            if here:
                return here
        return fits

    def lookup(self, cls: "Symbol", name: str) -> Optional[list["Symbol"]]:
        """What ``cls.name`` finds: the class's own methods of that name, else
        those of the nearest ancestor that has any. An empty list when the
        lookup ends at a class that only declares the name, and ``None`` when
        no class of the run has it."""
        level: list[str] = [cls.id]
        seen: set[str] = {cls.id}
        while level:
            found = [m for class_id in level for m in self._methods.get((class_id, name), ())]
            if any(
                self._declares(class_id, name) and (class_id, name) not in self._methods
                for class_id in level
            ):
                return []
            if found:
                return found
            parents = {
                parent for class_id in level
                for parent, _edge_id in self._parents.get(class_id, ())
            }
            level = sorted((parents - seen) & self.by_id.keys())
            seen |= parents
        return None

    def method(
        self, cls: "Symbol", name: str, arguments: int, *, virtual: bool = False,
    ) -> list["Symbol"]:
        """What a call of ``cls.name`` with ``arguments`` arguments runs.

        Only a method that takes that many: a lone ``GetName()`` is not the
        ``GetName(nsAString&)`` declared beside it and defined in a file the
        tree lacks. Definitions that still tie are one function written once
        per platform (``#ifdef``) when their signatures agree; overloads whose
        signatures differ are a choice this cannot make, and answer nothing.

        ``virtual``: the call goes through a generated base's virtual method.
        Only the class's OWN method implements that one. An ancestor's does
        when the ancestor derives from the base too, and then it is asked
        itself; a sibling base's method of the name overrides nothing.
        """
        methods = self._methods.get((cls.id, name)) if virtual else self.lookup(cls, name)
        found = [
            m for m in methods or ()
            if (bounds := arity_bounds(m)) is None or bounds.admits(arguments)
        ]
        return found if one_function(found) else []


def one_function(found: list["Symbol"]) -> bool:
    """Are ``found`` the definitions of ONE function (one signature)?"""
    return len({m.signature for m in found}) == 1
