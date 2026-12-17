# SPDX-License-Identifier: AGPL-3.0-or-later
"""C++ classes as the interface-definition linkers look them up.

Gecko's IPDL, WebIDL and XPIDL declarations are compiled to C++ that calls
hand-written classes by a documented naming rule. Their linkers
(``ipdl_actor`` and its siblings) ask the same three questions of the C++ side,
answered here once:

- which classes derive from a generated base (:meth:`CppClasses.deriving`),
- which class a written name means (:meth:`CppClasses.named`), and
- which method a class answers a name with (:meth:`CppClasses.method`).

Every answer is the strict one, because an edge built on a guess is worse than
none: a name two unrelated classes answer to names neither, an inheritance edge
the inheritance linker itself marked a guess (``disambiguation_fallback``) is
not walked, and a method is a class's own only when its qualified name agrees.

``path_affinity`` is the rule for a declaration that exists once per platform
(``widget/cocoa/PCompositorWidget.ipdl`` beside ``widget/gtk/PCompositorWidget.ipdl``):
the one sharing the most leading directories with the C++ file.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Optional

from ..member_names import member_short_name
from ..overload_arity import arity_bounds
from ._transitive_bases import (
    build_inheritance_edge_index,
    collect_transitive_base_origins,
)
from .type_hierarchy import build_method_index

if TYPE_CHECKING:
    from ..ir import Symbol
    from .registry import LinkerContext

#: The languages whose declarations a build turns into C++.
INTERFACE_DEFINITION_LANGUAGES = frozenset({"ipdl", "webidl", "xpidl"})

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

    ``RefPtr<dom::CacheChild>`` and ``const dom::CacheChild*`` are both
    ``dom::CacheChild``; the template arguments of the class itself are
    dropped.
    """
    while (match := _POINTER_TEMPLATE.fullmatch(written.strip())) is not None:
        written = match["held"]
    bare = _TEMPLATE_ARGUMENTS.sub("", written).replace("*", "").replace("&", "")
    words = [w for w in bare.split() if w not in ("const", "class", "struct")]
    return words[-1].removeprefix("::") if words else ""


def names_fit(declared: str, written: str) -> bool:
    """Can ``written`` name the class declared as ``declared``? One of the two
    ends with the other on a ``::`` boundary."""
    return f"::{declared}".endswith(f"::{written}") or f"::{written}".endswith(f"::{declared}")


def path_affinity(candidates: Iterable["Symbol"], path: str) -> list["Symbol"]:
    """Of ``candidates``, those sharing the most leading directories with ``path``."""
    here = path.split("/")[:-1]

    def shared(symbol: "Symbol") -> int:
        count = 0
        for ours, theirs in zip(here, symbol.path.split("/")[:-1], strict=False):
            if ours != theirs:
                break
            count += 1
        return count

    ranked = [(shared(symbol), symbol) for symbol in candidates]
    best = max((count for count, _symbol in ranked), default=0)
    return [symbol for count, symbol in ranked if count == best]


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
                owner = _ANONYMOUS.sub("", method.qualified_name or "").rpartition("::")[0]
                if names_fit(self.by_id[class_id].qualified_name or "", owner):
                    self._methods.setdefault((class_id, short), []).append(method)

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

    def members(self, cls: "Symbol", name: str) -> list["Symbol"]:
        """The methods ``cls.name`` can mean: the class's own of that name,
        else those of the nearest ancestor that has any."""
        level: list[str] = [cls.id]
        seen: set[str] = {cls.id}
        while level:
            found = [m for class_id in level for m in self._methods.get((class_id, name), ())]
            if found:
                return found
            parents = {
                parent for class_id in level
                for parent, _edge_id in self._parents.get(class_id, ())
            }
            level = sorted(parents - seen)
            seen |= parents
        return []

    def method(
        self, cls: "Symbol", name: str, arguments: Optional[int] = None,
    ) -> list["Symbol"]:
        """What ``cls.name(...)`` runs, of :meth:`members`.

        With ``arguments``, the count the generated call passes, only a method
        that takes it: a lone ``GetName()`` is not the ``GetName(nsAString&)``
        declared beside it and defined in a file the tree lacks. Definitions
        that still tie are one function written once per platform (``#ifdef``)
        when their signatures agree; overloads whose signatures differ are a
        choice this cannot make, and answer nothing.
        """
        found = [
            m for m in self.members(cls, name)
            if arguments is None or (bounds := arity_bounds(m)) is None
            or bounds.admits(arguments)
        ]
        return found if one_function(found) else []


def one_function(found: list["Symbol"]) -> bool:
    """Are ``found`` the definitions of ONE function (one signature)?"""
    return len({m.signature for m in found}) == 1
