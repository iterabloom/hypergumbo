# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence that a framework pattern file may label a symbol.

WHAT IT DECIDES. A framework pattern row (``frameworks/*.yaml``) matches a
symbol by a name: a decorator, a base class, an annotation, a method name. A
name says nothing by itself: a C++ ``class Compile : public Task`` has the
base class celery's ``^Task$`` row names, and a compiler's ``class
Schema(Node)`` the one graphene's ``^(Node|...)$`` row names. The framework
label takes two pieces of evidence besides the name (the owner's rule):

1. The symbol is written in the framework's language. A pattern file's
   ``language:`` names the language, or a list; a name is widened to its
   family (:data:`LANGUAGE_FAMILIES`: JavaScript, TypeScript, Vue and Svelte
   are one; Java, Kotlin, Scala and Groovy; C and C++; C# and F#), since a
   JVM framework's annotations are written the same from Kotlin as from
   Java, and a Vue or Svelte file's script is JavaScript. ``multi`` (and a
   missing value) names no language: the eight convention files that say
   ``multi`` apply to every language, row by row (the other four,
   ``go-net-http``, ``node-http``, ``python-http-server`` and ``otp``, name
   their language). :func:`language_family` is the rule;
   ``framework_patterns`` applies it to definition rows and usage rows alike.

2. The framework is imported or declared. The repository-level half is the
   profile's (``profile.refine_frameworks``): a framework is loaded only when
   a manifest declares it or production code imports it. The file-level half
   is :class:`ImportEvidence`: in a language whose names have to be imported
   into the code that uses them, the symbol's file (its UNIT, below) must
   import one of the framework's modules, directly or through a chain of the
   repository's own modules no longer than :data:`MAX_CHAIN_HOPS`. A monorepo
   whose one Python tool uses celery then labels that tool's tasks and no
   class anywhere else.

THE UNIT, PER LANGUAGE. Where a file's names can come from decides where the
import is looked for:

- :data:`FILE_SCOPED_LANGUAGES` (Python, the JavaScript family, Rust,
  Swift): a name from another module is imported in the file that uses it,
  or written qualified by the module (``actix_web::get``). The unit is the
  file.
- :data:`PACKAGE_SCOPED_LANGUAGES` (Go and the JVM family): a file sees
  every name of its package without importing it (a Go route registered on a
  package-level ``r`` made in a sibling file). The package is the directory,
  so the unit is the file's directory.
- Every other language: names arrive by convention and not by import (Rails
  and Zeitwerk autoload, Laravel's facade aliases, PHP and C# namespaces and
  C#'s global usings, Elixir's ``use``, C and C++ includes that travel
  through headers). There is no per-file import to require, and the declared
  dependency with the language is the evidence: :func:`unit_of` gives no
  unit, and no import is asked for.

A pattern file whose framework works by convention in a file-scoped language
(Next.js, Nuxt, Remix and SvelteKit files are routes by where they are and
what they export, and need not import anything) says ``evidence:
dependency`` and is not asked for an import either.

THE CHAIN. A file reaches a framework when it imports one of the
framework's modules, or imports one of the repository's own files that
reaches it within :data:`MAX_CHAIN_HOPS` hops: ``from .app import celery``
then ``@celery.task`` (one hop), a base class re-exported through a compat
module (two). An import names one of the repository's files when the edge
was resolved to a symbol of that file, when it is a relative path
(``./routes/users``, Python's ``..util``) that names one, or when the
repository has exactly one file whose path ends with the whole of the
module's dotted or slashed name (``pkg.compat`` for ``src/pkg/compat.py``; a
package's ``__init__``, ``index``, ``mod`` or ``lib`` file stands for its
directory). A name two files end with names neither, and ``django.urls`` does
not name the project's ``app/urls.py``.
In Python, whose import edges name what they import, the chain follows
the name the label rests on (:meth:`ImportEvidence.carries`): ``Task`` of
``class Heavy(Task)``, ``celery`` of ``@celery.task``, ``router`` of
``router.add_api_route(...)``. The file imports that name from one of the
repository's files that imports the framework, or from one that imports the
same name on. A file that imports an unrelated helper from a module using
celery takes nothing of celery's from it, and a row that matched no name of
the file (the symbol's own name) asks the file itself for the import. The
JavaScript family, Rust and Swift record which module a file imports and
not which names, so there the chain follows the module.
The chain is followed from the importer to the imported only: a module
imported BY a framework user does not use the framework. It runs through
files only. A Go or JVM file cannot re-export a name it imported (a Java
class sees what it imports and its own package), so a package that imports
another package of the repository, one that uses Guice, takes none of
Guice's names from it: the package's own files must import the framework.

:meth:`ImportEvidence.holds` answers the question for one file and a set of
modules, whoever asks it: a framework label, an analyzer's route marker
(``route_evidence``), a linker's framework-named site.

COST. The import graph is read once per analysis; each framework's reach
is one breadth-first pass over the files that import it, made the first
time a label of that framework is asked about. A label then costs one
dictionary lookup, whatever the number of symbols and frameworks.
"""
from __future__ import annotations

import posixpath
import re
from collections import deque
from collections.abc import Iterable
from typing import TYPE_CHECKING

from .profile import _module_match_kind as module_match_kind

if TYPE_CHECKING:
    from .ir import Edge, Symbol

#: Languages one framework file's language stands for.
LANGUAGE_FAMILIES: tuple[frozenset[str], ...] = (
    frozenset({"javascript", "typescript", "vue", "svelte"}),
    frozenset({"java", "kotlin", "scala", "groovy"}),
    frozenset({"c", "cpp"}),
    frozenset({"csharp", "fsharp"}),
)

#: ``language:`` values that name no language.
NO_LANGUAGE: frozenset[str] = frozenset({"multi", "unknown"})

#: Languages whose files import each name they take from another module.
FILE_SCOPED_LANGUAGES: frozenset[str] = frozenset({
    "python", "javascript", "typescript", "vue", "svelte", "rust", "swift",
})

#: Languages whose files see their whole package (= directory) unimported.
PACKAGE_SCOPED_LANGUAGES: frozenset[str] = frozenset({
    "go", "java", "kotlin", "scala", "groovy",
})

#: How many of the repository's own modules may stand between a file and
#: the framework module it reaches.
MAX_CHAIN_HOPS = 2

#: Languages whose import edges name what they import (``from .app import
#: celery``): the chain follows the matched name, not any import.
NAMED_CHAIN_LANGUAGES: frozenset[str] = frozenset({"python"})

#: What separates the parts of a module name (Python and JVM dots, npm and Go
#: slashes, Rust ``::``, PHP backslashes).
_MODULE_SEPARATORS = re.compile(r"::|[./\\]")

#: File stems that stand for their directory (a package's own module).
_PACKAGE_STEMS = frozenset({"__init__", "index", "mod", "lib"})


def language_family(languages: object) -> frozenset[str] | None:
    """The languages a framework file's ``language:`` admits, or ``None`` for all.

    ``languages`` is the file's value: one name, a list of names, or nothing.
    Each name is widened to its family (:data:`LANGUAGE_FAMILIES`). A value
    that names no language (``multi``, ``unknown``, empty) admits every
    language.
    """
    if isinstance(languages, str):
        names = {languages}
    elif isinstance(languages, (list, tuple, set, frozenset)):
        names = {n for n in languages if isinstance(n, str)}
    else:
        names = set()
    names = {n for n in names if n and n not in NO_LANGUAGE}
    if not names:
        return None
    widened = set(names)
    for family in LANGUAGE_FAMILIES:
        if family & names:
            widened |= family
    return frozenset(widened)


def unit_of(path: str, language: str | None) -> str | None:
    """The unit a file's imports are looked for in, or ``None`` when its
    language takes names by convention (the repository is the unit)."""
    if language in FILE_SCOPED_LANGUAGES:
        return path
    if language in PACKAGE_SCOPED_LANGUAGES:
        return posixpath.dirname(path) + "/"
    return None


def _module_parts(module: str) -> tuple[str, ...]:
    return tuple(p for p in _MODULE_SEPARATORS.split(module) if p)


def _path_parts(path: str) -> tuple[str, ...]:
    """A file's path as module parts: no extension, a package's own module
    (``__init__``, ``index``, ``mod``, ``lib``) standing for its directory."""
    stem, _ext = posixpath.splitext(path)
    parts = tuple(p for p in stem.split("/") if p)
    if len(parts) > 1 and parts[-1] in _PACKAGE_STEMS:
        parts = parts[:-1]
    return parts


class ImportEvidence:
    """Which units of the repository reach which framework modules.

    Built from the analysis' ``imports`` edges and its symbols (for the files
    the repository has and their languages). See the module docstring.
    """

    def __init__(self, symbols: Iterable[Symbol], edges: Iterable[Edge]) -> None:
        path_of: dict[str, str] = {}
        language_of: dict[str, str] = {}
        for s in symbols:
            if s.path:
                path_of[s.id] = s.path
                if s.language:
                    language_of.setdefault(s.path, s.language)
        self._language_of = language_of
        # Module parts of every file of a scoped language, by last part.
        by_last: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        for path, language in language_of.items():
            if unit_of(path, language) is None:
                continue
            parts = _path_parts(path)
            if parts:
                by_last.setdefault(parts[-1], []).append((parts, path))
        self._by_last = by_last
        #: unit -> [(lowercased module, language of the import)]
        self._direct: dict[str, list[tuple[str, str]]] = {}
        #: unit -> the units that import it
        self._importers: dict[str, set[str]] = {}
        #: unit -> imported name -> the repository's units it comes from
        self._names: dict[str, dict[str, set[str]]] = {}
        #: unit -> imported name -> the modules (lowercased) it is imported from
        self._bound: dict[str, dict[str, set[str]]] = {}
        #: (modules, languages) -> reach, for :meth:`holds`
        self._reaches: dict[
            tuple[frozenset[str], frozenset[str] | None], dict[str, int]
        ] = {}
        for edge in edges:
            if edge.edge_type != "imports":
                continue
            self._read_import(edge, path_of)

    def _read_import(self, edge: Edge, path_of: dict[str, str]) -> None:
        dst_fields = edge.dst.split(":")
        src_path = path_of.get(edge.src) or (edge.src.split(":") + [""])[1]
        if len(dst_fields) < 2 or not src_path:
            return
        language, module = dst_fields[0], dst_fields[1]
        src_unit = unit_of(src_path, self._language_of.get(src_path, language))
        if src_unit is None:
            return
        # The module is kept as written whether or not it also names one of
        # the repository's files: a vendored copy of the framework does not
        # make ``import django.urls`` stop being an import of django.
        self._direct.setdefault(src_unit, []).append((module.lower(), language))
        if len(dst_fields) > 3 and dst_fields[3]:
            self._bound.setdefault(src_unit, {}).setdefault(
                dst_fields[3], set(),
            ).add(module.lower())
        target = self._repository_file(module, src_path)
        if target is not None:
            target_unit = unit_of(target, self._language_of[target])
            if target_unit is not None and target_unit != src_unit:
                self._importers.setdefault(target_unit, set()).add(src_unit)
                if len(dst_fields) > 3:
                    self._names.setdefault(src_unit, {}).setdefault(
                        dst_fields[3], set(),
                    ).add(target_unit)

    def _repository_file(self, module: str, src_path: str) -> str | None:
        """The repository's file an import names, or ``None``."""
        if module in self._language_of:
            return module
        relative = module.startswith(".")
        if relative and posixpath.splitext(src_path)[1] == ".py":
            # Python: one dot is the importer's package, each further dot
            # its parent; the rest is dotted.
            rest = module.lstrip(".")
            base = posixpath.dirname(src_path)
            for _ in range(len(module) - len(rest) - 1):
                base = posixpath.dirname(base)
            wanted = _path_parts(base) + _module_parts(rest)
        elif relative:
            joined = posixpath.normpath(
                posixpath.join(posixpath.dirname(src_path), module),
            )
            wanted = _path_parts(joined)
        else:
            wanted = _module_parts(module)
        if not wanted:
            return None
        found = [
            path for parts, path in self._by_last.get(wanted[-1], ())
            if parts[-len(wanted):] == wanted
        ]
        return found[0] if len(found) == 1 else None

    def carries(self, unit: str, name: str, reach: dict[str, int]) -> bool:
        """Whether ``unit`` imports ``name`` from one of the repository's
        files that imports the framework itself (hop 0 of ``reach``),
        directly or through files that import the same name on, within
        :data:`MAX_CHAIN_HOPS` imports."""
        frontier = {unit}
        seen = {unit}
        for _ in range(MAX_CHAIN_HOPS):
            following: set[str] = set()
            for current in frontier:
                for target in self._names.get(current, {}).get(name, ()):
                    if reach.get(target) == 0:
                        return True
                    if target not in seen:
                        seen.add(target)
                        following.add(target)
            frontier = following
        return False

    def binds(self, unit: str, name: str, modules: frozenset[str]) -> bool:
        """Whether ``unit`` itself imports ``name`` from one of ``modules``
        or from a module under one (``from pkg.web import handler``; ``import
        pkg`` binds ``pkg``). The name is the one the import statement
        imports: a name the file renames (``import X as Y``) is not bound
        under its new name."""
        return any(
            module_match_kind(imported, wanted)
            for imported in self._bound.get(unit, {}).get(name, ())
            for wanted in modules
        )

    def holds(
        self, path: str, language: str | None, modules: frozenset[str],
        names: Iterable[str] = (),
    ) -> bool | None:
        """Whether the file ``path`` of ``language`` reaches one of
        ``modules``: its unit imports one, or (in a language whose files
        name what they import) it imports one of ``names`` along the chain,
        or (elsewhere) the chain of modules reaches one. ``None`` when the
        language has no unit: its names come by convention, and what is
        asked for there is the declared dependency, the caller's to read.

        The import has to be written in the language's family: a JavaScript
        file reaches nothing a Python file of the same directory imports.
        """
        unit = unit_of(path, language)
        if unit is None:
            return None
        family = language_family(language)
        key = (modules, family)
        if key not in self._reaches:
            self._reaches[key] = self.reach(modules, family)
        reach = self._reaches[key]
        hops = reach.get(unit)
        if hops is None:
            return False
        if hops == 0 or language not in NAMED_CHAIN_LANGUAGES:
            return True
        return any(self.carries(unit, name, reach) for name in names)

    def language_of(self, path: str) -> str | None:
        """The language of the repository's file ``path``, as its symbols say."""
        return self._language_of.get(path)

    def reach(
        self, modules: frozenset[str], languages: frozenset[str] | None,
    ) -> dict[str, int]:
        """Every unit that reaches one of ``modules`` (lowercased), imported
        in one of ``languages`` (``None``: any), with its number of hops."""
        hops: dict[str, int] = {}
        queue: deque[str] = deque()
        for unit, imports in self._direct.items():
            if any(
                (languages is None or language in languages)
                and any(module_match_kind(module, m) for m in modules)
                for module, language in imports
            ):
                hops[unit] = 0
                queue.append(unit)
        while queue:
            unit = queue.popleft()
            # A package (a unit ending in "/") passes on nothing: Go and the
            # JVM languages cannot re-export an imported name.
            if hops[unit] >= MAX_CHAIN_HOPS or unit.endswith("/"):
                continue
            for importer in self._importers.get(unit, ()):
                if importer not in hops:
                    hops[importer] = hops[unit] + 1
                    queue.append(importer)
        return hops
