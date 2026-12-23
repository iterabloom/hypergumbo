# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence that an analyzer's route marker is an HTTP route.

WHAT IT DECIDES. The language analyzers mint a route marker
(``analyze.base.make_route_symbol``, ``meta.framework_role`` ``route`` /
``route_mount`` / ``route_include``) for a call SHAPED like a registration:
``get '/x' do`` in any Ruby file, ``Route::get('/y', ...)`` in any PHP file,
``app.get('/x', h)`` on a receiver named ``app``/``router``/``server`` in any
JavaScript file, ``r.GET("/x", h)`` / ``mux.HandleFunc("/x", h)`` in any Go
file. A shape is a name, and a name is no evidence (the rule
:mod:`framework_evidence` applies to framework labels): a build script's own
``get`` helper, or a cache's ``table.get('/a', fn)``, became an HTTP route and
an entrypoint in a repository with no web framework at all.

A marker names no framework. What it claims is that SOME web framework of its
language registers the route, so the evidence it needs is one of those:

- the SERVER FRAMEWORKS of the marker's language (:func:`server_frameworks`):
  every shipped pattern file of the language's family with a ``route`` row,
  plus the routers the analyzers recognise that no such file covers
  (:data:`EXTRA_ROUTERS`: Go's ``net/http``, Koa's routers, Hanami, React
  Router's ``<Route>`` element);
- a registration that belongs to one framework asks for that one
  (:data:`REGISTRATION_FRAMEWORKS`): ``api.add_resource(Users, '/users')`` is
  flask-restful's, and a file that imports only Flask or aiohttp does not
  make it a route;
- in a language whose names arrive by convention (Ruby, PHP, Elixir, a Play
  ``conf/routes`` file, which is no source file at all;
  ``framework_evidence.unit_of`` gives no unit), the repository declares one
  of them: it is among the profile's frameworks (dev frameworks included:
  a framework demoted for want of an import is declared still). Where the
  analyzer reads one framework's convention only (Laravel's ``Route::``
  facade, Play's routes file), that framework is the one asked for
  (:data:`CONVENTION_FRAMEWORKS`);
- in a language whose files import their names (``unit_of`` gives a file or
  a package), an import of one of their modules reaches the marker's unit,
  by the rules of :class:`framework_evidence.ImportEvidence`: the unit's own
  import, a chain of files for the JavaScript family, Rust and Swift, and in
  Python the chain along the name the registration's callee starts with (the
  UsageContext the analyzer recorded on the marker's line:
  ``api`` of ``api.add_resource``). No framework of the repository's
  manifests is needed there: Go's ``net/http`` is declared nowhere.

NOT ASKED. A marker that already names its framework, through
``meta.framework`` (Starlette's, minted only for a ``Route`` imported from
starlette) or a framework ``route`` concept (written by
``framework_patterns.enrich_symbols``, whose gate it passed). A marker with no
host language (``discovery_language`` ``None``: the gRPC linker's routes made
from a service definition). This pass runs between enrichment and the route
materializer, so the markers the materializer and the linkers make later are
not asked either: they come from gated concepts or from protocol definitions.

COST. One import graph (:class:`ImportEvidence`), built only when the analysis
has a marker; each language family's server modules and reach are computed on
first use; a marker then costs a few dictionary lookups.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .framework_evidence import ImportEvidence, language_family
from .framework_patterns import (
    _CONVENTION_PATTERN_IDS,
    _FRAMEWORK_ALIASES,
    _evidence_modules,
    get_frameworks_dir,
    load_framework_patterns,
)
from .routes import route_of
from .taxonomy import get_language

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterable

    from .ir import Edge, Symbol, UsageContext

#: The ``framework_role`` values of a route marker.
ROUTE_ROLES: frozenset[str] = frozenset({"route", "route_mount", "route_include"})

#: Routers the analyzers mint markers for that no shipped pattern file with a
#: ``route`` row covers: language -> (detection ids, import modules). Go's
#: ``net/http`` ``HandleFunc``; Koa, Hono and Polka's ``router.get``; Hanami's
#: routes file; and the client routers whose ``<Route path=...>`` element and
#: ``createBrowserRouter([...])`` the JavaScript analyzer reads (React
#: Router's packages, and the routers that export a ``Route`` element of the
#: same shape).
EXTRA_ROUTERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "go": ((), ("net/http",)),
    "javascript": (("koa", "hono", "polka"), (
        "koa", "koa-router", "@koa/router", "hono", "polka",
        "react-router", "react-router-dom", "react-router-native", "wouter",
        "preact-router", "@solidjs/router", "solid-app-router",
    )),
    "ruby": (("hanami",), ("hanami",)),
}


#: The analyzers of a convention language that read one framework's
#: convention, and nothing else: language -> the framework ids one of which
#: the repository declares. The PHP analyzer mints markers for Laravel's
#: ``Route::`` facade only; a ``scala`` marker with no source unit comes from
#: Play's ``conf/routes`` file. A Ruby or Elixir marker reads a DSL several
#: frameworks share (Rails' routes and Sinatra's, Phoenix's router and
#: Plug.Router), and takes any of its language's.
CONVENTION_FRAMEWORKS: dict[str, frozenset[str]] = {
    "php": frozenset({"laravel"}),
    "scala": frozenset({"play"}),
}

#: A registration call that belongs to one framework: (language, the callee's
#: last name) -> (the pattern files whose modules are the evidence, further
#: modules). Its marker needs that framework, not any web framework of the
#: language: ``Api.add_resource(Resource, path)`` is flask-restful's (and its
#: fork flask-restx's, which keeps the call).
REGISTRATION_FRAMEWORKS: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, ...]]] = {
    ("python", "add_resource"): (("flask-restful",), ("flask_restx",)),
}


def _registration_modules(language: str, callees: Iterable[str]) -> frozenset[str] | None:
    """The modules a registration of one framework asks for (see
    :data:`REGISTRATION_FRAMEWORKS`), or ``None`` for any web framework."""
    for callee in callees:
        entry = REGISTRATION_FRAMEWORKS.get((language, callee.rsplit(".", 1)[-1]))
        if entry is None:
            continue
        pattern_files, extra = entry
        modules: set[str] = set(extra)
        for pattern_file in pattern_files:
            pattern_def = load_framework_patterns(pattern_file)
            if pattern_def is not None:  # pragma: no branch - the file ships
                modules |= _evidence_modules(pattern_def)
        return frozenset(modules)
    return None


def _first_root(name: str) -> str:
    """``api`` of ``api.add_resource``."""
    return name.split(".", 1)[0]


def server_frameworks(
    family: frozenset[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """The detection ids and import modules of the web frameworks of the
    language ``family`` (see the module docstring)."""
    ids: set[str] = set()
    modules: set[str] = set()
    for path in sorted(get_frameworks_dir().glob("*.yaml")):
        pattern_def = load_framework_patterns(path.stem)
        if (
            pattern_def is None
            or pattern_def.id in _CONVENTION_PATTERN_IDS
            or pattern_def.languages is None
            or not pattern_def.languages & family
            or not any(p.concept == "route" for p in pattern_def.patterns)
        ):
            continue
        ids.add(pattern_def.id)
        modules |= _evidence_modules(pattern_def)
    for language in family:
        extra_ids, extra_modules = EXTRA_ROUTERS.get(language, ((), ()))
        ids.update(extra_ids)
        modules.update(extra_modules)
    return frozenset(ids), frozenset(modules)


class RouteGate:
    """Which route markers have the evidence (see the module docstring)."""

    def __init__(
        self, symbols: list[Symbol], edges: list[Edge],
        usage_contexts: Iterable[UsageContext], detected: set[str],
    ) -> None:
        self._evidence = ImportEvidence(symbols, edges)
        self._detected = set(detected) | {_FRAMEWORK_ALIASES.get(f, f) for f in detected}
        #: (path, line) -> the callees registered there
        self._callees: dict[tuple[str, int], set[str]] = {}
        for ctx in usage_contexts:
            if ctx.context_name:
                self._callees.setdefault((ctx.path, ctx.span.start_line), set()).add(
                    ctx.context_name,
                )
        self._servers: dict[frozenset[str], tuple[frozenset[str], frozenset[str]]] = {}

    def admits(self, marker: Symbol) -> bool:
        """Whether ``marker`` keeps its place as a route."""
        info = route_of(marker)
        if info is not None and info["framework"]:
            return True
        family = language_family(marker.discovery_language)
        if family is None:
            # ``multi`` / ``unknown``: no language, so no framework of it.
            return False
        if family not in self._servers:
            self._servers[family] = server_frameworks(family)
        ids, modules = self._servers[family]
        # The file's own language, by its name: a Play ``conf/routes`` file
        # is the Scala analyzer's but no Scala source, and imports nothing.
        file_language = get_language(Path(marker.path))
        line = marker.span.start_line if marker.span is not None else 0
        callees = self._callees.get((marker.path, line), set())
        if file_language is not None:
            modules = _registration_modules(file_language, callees) or modules
        held = (
            self._evidence.holds(
                marker.path, file_language, modules,
                {_first_root(c) for c in callees},
            )
            if file_language in family else None
        )
        if held is None:
            asked = CONVENTION_FRAMEWORKS.get(marker.discovery_language or "", ids)
            return bool(asked & self._detected)
        return held


def drop_unevidenced_route_markers(
    symbols: list[Symbol], edges: list[Edge],
    usage_contexts: Iterable[UsageContext], detected: set[str],
) -> set[str]:
    """The ids of the analyzers' route markers without the evidence; the
    caller removes them and their edges."""
    markers = [
        s for s in symbols
        if s.language is None and s.discovery_language is not None
        and (s.meta or {}).get("framework_role") in ROUTE_ROLES
    ]
    if not markers:
        return set()
    gate = RouteGate(symbols, edges, usage_contexts, detected)
    return {m.id for m in markers if not gate.admits(m)}
