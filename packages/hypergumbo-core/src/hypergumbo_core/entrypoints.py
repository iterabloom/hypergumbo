# SPDX-License-Identifier: AGPL-3.0-or-later
"""Entrypoint detection for code analysis using YAML-driven pattern matching.

Detects entrypoints via semantic concepts from YAML framework patterns (ADR-3aaa):
- HTTP routes (Django, Flask, FastAPI, Express, Rails, Spring, etc.)
- CLI commands (Click, Typer, Cobra, oclif, etc.; an argparse CLI is a
  detection gap)
- WebSocket handlers
- Event and IPC handlers (an ``event_handler`` concept; Electron
  ``ipcMain`` handlers and Tauri commands as ``ipc_handler``)
- Go ``http.Handler`` implementations (their ``ServeHTTP`` method)
- Hosted applications: an application object a server or runtime hosts
  (a Flask / FastAPI ``app``, a Tornado / aiohttp application class) and a
  Verilog top module
- Background tasks (Celery, etc.)
- Scheduled jobs
- GraphQL resolvers
- Android lifecycle hooks
- Language conventions and structural entries: main functions and
  ``__main__`` guards, library exports, test functions, controllers,
  middleware, error handlers, forms, serializers, SPA bootstrap calls,
  shell scripts and HTML entry pages
- Electron: the main-process script and the preload script

Every kind has one ROLE in the entrypoint-kind registry
(``entrypoint_kinds``, ADR-0063); each set of kinds this module reads is a
role query (``REQUEST_INGRESS_KINDS``, ``PROGRAM_START_KINDS``,
``APPLICATION_KINDS``), with one exception: the two route kinds
(``HTTP_ROUTE``, ``WEBSOCKET_HANDLER``) are named directly where the
route-marker pass skips a symbol already filed as a route and where the
route-label dedup collapses duplicates by label.

Two detectors do not read YAML concepts: the route-marker pass (symbols an
analyzer or ``materialize_route_symbols`` minted with ``framework_role ==
'route'``) and ``_detect_script_modules`` (TS/JS files with top-level calls
and no inbound imports, which needs the edge set).

How It Works
------------
Entrypoint detection uses YAML framework patterns to identify "entry points"
into a codebase - places where execution typically starts or where external
requests arrive.

Detection is based on two mechanisms (ADR-3aaa):

1. **Definition-based patterns**: Matches decorators, base classes,
   and annotations on symbol definitions. E.g., @app.route, @Get(), extends
   RequestHandler, etc.

2. **Usage-based patterns**: Matches UsageContext records emitted
   by analyzers for call-based frameworks. E.g., path('/users', views.users)
   in Django, app.get('/users', handler) in Express.

The FRAMEWORK_PATTERNS phase enriches symbols with concept metadata
(meta.concepts) based on pattern matching. This module then maps those
concepts to entrypoint types.

Two public shapes come out of one detection (WI-vumig).
``detect_entrypoint_candidates`` is every candidate, deduplicated and ranked;
``apply_rank_floor_and_cap`` drops entries under ``MIN_ENTRYPOINT_CONFIDENCE``
(``apply_rank_floor``) and caps the rest by repo size
(``compute_entrypoint_cap`` of ``entrypoint_cap_basis``, the nodes that are not
external stand-ins; each kind first gets up to 40% of the cap, and the
overflow fills any slots left empty);
``detect_entrypoints`` is the two composed, the ranked overview every
reader uses. The survey writer calls the halves so it can also write
``request_ingress_entries(candidates)``: every request handler
(``REQUEST_INGRESS_KINDS``) before the floor and the cap, the completeness
list verify-claims' unseeded-ingress disclosure reads. It cannot come from
the capped list, because the per-kind cap drops route handlers in large
repos. For the same reason ``dead-code-maybe`` seeds its reachability walk
from ``apply_rank_floor(candidates)``, floored but never capped: the cap is a
display cap, and seeding from the capped list would make an entry past the
cap, and its whole call tree, a dead-code candidate (history: WI-mitoj).

Confidence Scores
-----------------
Base confidence is tiered: 0.99 a package's declared executable; 0.95 most
framework-pattern concepts (route_handler, go_http_handler, form, serializer,
servlet, ipc_handler, application and top_module take 0.90); 0.90 generic/route-marker
pass; 0.85 structural (shell script, HTML entry, main guard); 0.80 language
conventions (test functions, serialization callbacks, script modules) and C
``cmd_<name>`` commands; 0.75 library exports; 0.70 other naming
heuristics; 0.50 connectivity fallback; 0.05 route-looking handlers in
frontend files. A convention ``main`` takes its language's measured value
(``MAIN_FUNCTION_CONFIDENCE``: 0.95 or 0.90; 0.80 where the language
was not measured).

Connectivity Boost (concept-based only):
- Entrypoints with outgoing edges get a RANK_SCORE boost of
  min(0.25, log(1 + effective_out_degree) / 10), where the effective
  out-degree is the direct out-degree plus 0.5 x the callees' out-degree
  (one hop), scaled by language dominance (0.5 + 0.5 x language weight)
- LIBRARY_EXPORT entries with callers also get an in-degree boost of
  min(0.35, log(1 + in_degree) / 8), with the same language scale
- This ranks "interesting" entrypoints higher (those that call many functions)
- Entrypoints are sorted by final RANK_SCORE (highest first). `confidence`
  is pure detection reliability and carries only the base; the penalties and
  the boost live on `rank_score`, which is what ordering uses (ADR-0039).
- `rank_score` clamps at 1.0, so connected entries tie there. Entries of
  EQUAL rank_score order by what the entry IS (``entry_kind_tie_rank``): a
  package's declared executable (``package_executable``), then a program
  start (``PROGRAM_START_KINDS``, the program-start role of the
  entrypoint-kind registry: a ``main``, a ``__main__`` guard, Electron's main
  script), then routes and every other kind; then
  by detection `confidence`, then language weight, then effective
  out-degree, then path, start line, name and symbol id: a total order, so
  neither detection order nor the hash seed decides it (``_rank_order``).
  An entry without a numeric `confidence` raises (``_detection_confidence``)
  instead of sorting as 0 or 1. Ruling 3 of ADR-0039 fixes the score
  formula, not this order. Confidence is not the first tie key: it
  measures how sure detection is, and with it first every convention main
  would sort after every framework route among the entries saturated at
  1.0 (history: WI-fupap). The route-label dedup chooses by this same
  order; the connectivity fallback has its own (out-degree, then the same
  path, start line, name and symbol id).
- CONNECTIVITY_BASED fallback entrypoints skip the boost to avoid
  double-counting; TEST_FUNCTION entries, symbols in test files and
  ``boost_suppressed_ids`` (build wrappers, and demoted library exports that
  are vendored or on an infrastructure path) skip it too, so the boost cannot
  undo their demotion

Connectivity-Based Fallback:
- When no detected entry would stay at or above the rank floor
  (``MIN_ENTRYPOINT_CONFIDENCE``) -- none was found, or, as in a library
  whose only detected entries are its tests, every one was penalised under
  it -- the system falls back to selecting the most-connected callable
  symbols (functions, methods, constructors); the picks take the path
  penalties and no boost
- Base confidence: 0.50 (below every concept-based tier except the 0.05
  given to route-looking handlers in frontend files)
- At most 5 fallback entrypoints are selected, ranked by out-degree, equal
  out-degrees by path, start line, name and symbol id
- It gives --entry auto something to start from in a repo with no
  matching YAML patterns. The list can still come out empty: a repo with
  no callable that has an outgoing edge gets no pick, and a pick in test
  code ranks 0.50 x 0.1 = 0.05, under the floor; with no entry left,
  ``slice --entry auto`` exits with an error

Ranking Penalties (``rank_score`` only, applied before the boost):
- Test code (``paths.is_test_node``: the broad ``is_test_file`` path
  heuristic plus test annotations such as ``#[test]`` or ``@Test``): x 0.1
- Utility / example / docs files (``is_utility_file``): x 0.5
- Vendored or derived code (``supply_chain_tier >= 3``): x 0.3
- Maven/Gradle build wrappers (``mvnw`` / ``gradlew`` shell scripts): x 0.1,
  and the boost is suppressed (WI-batit)
- Go ``main()`` under a ``cmd/`` directory preceded by 2+ path components:
  x 0.5, so plugin shims do not outrank the primary binary
- Library-export demotion: x 0.1 for a LIBRARY_EXPORT whose OWN language has
  an entry whose role says it hosts an application (``APPLICATION_KINDS``:
  a program start, a command, a hosted application, a request handler, a
  scheduled task) in PRODUCTION code: one in a test, utility / example or vendored file (any
  ``path_rank_penalties`` names) does not count, so a few Python helper
  scripts do not bury a Lean library's exports, and a library's test-tree
  mains do not bury its API. One production entry is enough: no count.
  The exception: the exports of a JavaScript / TypeScript package whose
  nearest ``package.json`` declares a non-empty ``exports`` field (a string,
  a subpath map, a conditions map) are not demoted. That field is the
  package's own list of what consumers may import, so those symbols are its
  API even when the package also runs a server (vite: the dev server and the
  exported API are one package). ``main`` / ``module`` / ``types`` do not
  count: applications declare them too. The manifest is read from
  ``repo_root``; a list detected without one applies the plain demotion.
  A vendored (tier >= 3) export is demoted in
  every language. A demoted export also skips the boost when it is vendored
  or sits on an infrastructure path (``paths.is_infrastructure_path``:
  telemetry/, metrics/, logging/, ...); an infrastructure-path export that
  was not demoted keeps the boost.

One Entrypoint Per Symbol (INV-liraj):
- When several detectors classify the same symbol (e.g. a function that is
  both main() and a CLI command), the most CONFIDENT entry is kept, so a
  less confident detector cannot take a symbol by running first; between
  entries of equal confidence the earlier one is kept (the earlier
  detector, and within the concept pass the concept listed first), so
  there the kind does follow that order. Separately, framework_patterns drops the
  library_export concept from route markers upstream, so a route marker is
  never filed as a library export (INV-liraj).
- Three further dedups follow: when several entries share a symbol NAME,
  C-style forward declarations (``declaration`` modifier) are dropped in
  favour of the definition; a file's MAIN_GUARD entry is dropped when the
  same file also has a MAIN_FUNCTION on a function, the main the guard runs,
  and no other entry is dropped by it (INV-hosuh, WI-tuvun, audit 0027 B);
  and route entries sharing one ``HTTP <METHOD> <path>`` or ``WS <path>``
  label collapse to the one the entry order puts first. That last dedup
  runs after the ranking adjustments below, on the final ``rank_score`` and
  then the tie-break above: detection order does not choose among equals,
  and a duplicate in a test file does not displace the production route.

Post-Processing Filters (INV-mahap):
- Minimum confidence threshold (MIN_ENTRYPOINT_CONFIDENCE = 0.10): entries below
  this threshold are excluded. This removes noise entries like library_export
  entries demoted to 0.075-0.08 when semantic entries exist, and test-file
  entries penalized to 0.08.
- Size-scaled cap (``compute_entrypoint_cap``: node_count // 100, clamped to
  50-500): prevents output flooding for repos with hundreds of
  high-confidence entries (e.g., microservice gateways). When it applies,
  ``_diversity_cap`` first gives each kind up to 40% of the cap, then fills
  any slots still empty from the overflow.
- Where a cut (a kind's quota, the cap, the fill) falls inside a group of
  EQUAL rank_score, ``take_dealing_ties`` deals that group's slots
  round-robin across source files: every file with a tied entry gets one
  before any file gets a second. A cut by rank order alone would give every
  tied slot to the files whose entries sort first, so a minority-language
  service (an Express ``/scan`` beside eighty saturated Flask routes) would
  lose all of them: its routes reach 1.0 too, and language weight sorts
  them last. Raising the ceiling would not help, because the connectivity boost
  is halved for a minority language. An entry of a lower score than the
  group is still cut: a route that stops at 0.99 does not join a group at
  1.0.
"""
from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, List, Mapping, Optional, Sequence

import re
from pathlib import Path

from .entrypoint_kinds import (
    APPLICATION_ROLES,
    ROLE_PROGRAM_START,
    ROLE_REQUEST_INGRESS,
    EntrypointKind as EntrypointKind,
    all_known_entrypoint_kinds as all_known_entrypoint_kinds,
    kind_tie_rank,
    kinds_with_role,
)
from .framework_roles import is_call_site_stand_in
from .ir import Symbol, Edge, is_external_boundary
from .routes import method_token, route_of
from .js_package_entry import declares_exports_map, nearest_package_root
from .paths import is_infrastructure_path, is_test_node, is_utility_file
from .taxonomy import JS_TS_LANGUAGES


# File path patterns that indicate frontend UI code (React, Vue, Angular, Svelte).
# Symbols in these paths should not be classified as server-side HTTP routes.
_FRONTEND_PATH_RE = re.compile(
    r"(?:^|/)(?:components|views|pages|layouts|widgets|screens|ui)/"
    r"|\.(?:tsx|jsx|vue|svelte)$",
    re.IGNORECASE,
)

# Import patterns that indicate frontend framework code.
# If a symbol's file imports from these, it's UI code not server routes.
_FRONTEND_IMPORT_PREFIXES = frozenset({
    "react", "react-dom", "@angular/core", "@angular/common",
    "vue", "svelte", "@sveltejs", "solid-js", "preact",
    "next/link", "next/router", "next/navigation",
    "@remix-run/react", "gatsby",
})


def _is_frontend_file(sym: Symbol) -> bool:
    """Check if a symbol is in a frontend UI file.

    Uses file path patterns and import metadata to detect React, Vue,
    Angular, and Svelte component files.  Used to suppress false-positive
    http_route classification on frontend event handlers (WI-ronik).
    """
    if sym.path and _FRONTEND_PATH_RE.search(sym.path):
        return True
    # Check imports in symbol metadata
    if sym.meta:
        imports = sym.meta.get("imports", [])
        for imp in imports:
            mod = imp.get("module", "") if isinstance(imp, dict) else str(imp)
            if any(mod.startswith(prefix) for prefix in _FRONTEND_IMPORT_PREFIXES):
                return True
    return False

# Minimum rank_score for entrypoint inclusion (a rank floor on rank_score,
# not on confidence despite the name, applied by apply_rank_floor_and_cap).
# Library_export entries demoted to 0.075 fall below it, so they do not
# appear in --list-entries or --entry auto candidate lists (INV-mahap).
MIN_ENTRYPOINT_CONFIDENCE: float = 0.10

# Base entrypoint cap for small repos (< 5000 nodes).
# For larger repos, the cap scales proportionally via compute_entrypoint_cap().
BASE_ENTRYPOINT_CAP: int = 50

# Absolute maximum entrypoint cap, even for very large repos.
# Prevents pathological output for repos with 100K+ symbols.
MAX_ENTRYPOINT_CAP: int = 500

# Alias of BASE_ENTRYPOINT_CAP for importers of the older name (nothing in
# this repository imports it).
MAX_ENTRYPOINT_COUNT: int = BASE_ENTRYPOINT_CAP


def compute_entrypoint_cap(node_count: int) -> int:
    """Compute the entrypoint cap based on repo size (number of symbols).

    Small repos (< 5000 nodes): BASE_ENTRYPOINT_CAP (50).
    Larger repos: scales as node_count // 100 (1% of symbols),
    floored at BASE_ENTRYPOINT_CAP, capped at MAX_ENTRYPOINT_CAP.

    Examples:
        500 nodes   → 50  (base)
        5000 nodes  → 50  (base)
        10000 nodes → 100
        25000 nodes → 250
        90000 nodes → 500 (capped)

    Args:
        node_count: Total number of symbols in the behavior map.

    Returns:
        Maximum number of entrypoints to return.
    """
    scaled = max(BASE_ENTRYPOINT_CAP, node_count // 100)
    return min(scaled, MAX_ENTRYPOINT_CAP)


def entrypoint_cap_basis(nodes: Sequence[Symbol | Mapping[str, object]]) -> int:
    """The node count :func:`compute_entrypoint_cap` sizes the cap by.

    Every node except the external-boundary stand-ins
    (:func:`~hypergumbo_core.ir.is_external_boundary`): the cap scales with
    the repository's code, and a stand-in is one node per external name the
    code reaches, minted, merged or split by the boundary pass. Counting
    them would let a change that only mints stand-ins move the cap, and
    with it which entries the overview keeps (history: WI-mitoj). Accepts
    live symbols or the dicts of a saved map.
    """
    return sum(1 for node in nodes if not is_external_boundary(node))


#: The entrypoint kinds whose handler RECEIVES AN EXTERNAL REQUEST: the
#: request-ingress role of the entrypoint-kind registry (an HTTP route, a
#: controller action, a Go ``http.Handler``, a WebSocket handler, middleware,
#: an error handler, a GraphQL server). A framework hands that request to the
#: handler as a parameter or a framework global, not through a call the
#: catalogue can match, so it is never a taint source by itself (WI-ritog);
#: ``verify_claims`` withholds a clean ``untrusted_input`` / ``net_recv``
#: verdict while such a handler exists (WI-fuzik, ADR-0049 ruling 3). Kinds
#: that run on a schedule, a CLI, an in-process event or a test receive no
#: request and have other roles.
REQUEST_INGRESS_KINDS: frozenset[str] = frozenset(
    k.value for k in kinds_with_role(ROLE_REQUEST_INGRESS))


#: The entrypoint kinds that START A PROGRAM: the program-start role of the
#: entrypoint-kind registry, a closed set (audit 0027): the
#: package's declared executables (``package_executable``), the convention
#: ``main`` (and a framework type the runtime starts as the program, such as
#: an IOApp: the ``entrypoint`` concept), a module ``__main__`` guard and
#: Electron's main-process script. A server's application object and the
#: Verilog top module are NOT program starts: ``hosted_application``.
#: Among entries of equal ``rank_score`` the declared executables come first,
#: then the other program starts, then every other kind
#: (:func:`entry_kind_tie_rank`); ``slice --entry auto`` gives them all its
#: 2x boost and picks the repository's own Go binary among them; the
#: INV-hosuh dedup groups them by file. A CLI framework's parse call
#: (argparse, fire, kong, OptionParser) is not detected: it is a call, and
#: a YAML ``decorator:`` row matches decorator syntax only.
PROGRAM_START_KINDS: frozenset[EntrypointKind] = kinds_with_role(ROLE_PROGRAM_START)


#: The entrypoint kinds whose production entries say a language HOSTS AN
#: APPLICATION, so the library-export demotion demotes that language's
#: exports: the roles in ``entrypoint_kinds.APPLICATION_ROLES`` (program
#: start, command, hosted application, request ingress, scheduled). Read from
#: the registry's roles, not listed by hand, so a new kind of one of those
#: roles (as ``main_guard``, middleware and error handlers are) counts
#: without an edit here.
APPLICATION_KINDS: frozenset[EntrypointKind] = kinds_with_role(*APPLICATION_ROLES)


def entry_kind_tie_rank(ep: "Entrypoint") -> int:
    """The first key among entries of equal ``rank_score``: 0, 1 or 2.

    0. the package's declared executable (``package_executable``: a
       package.json ``bin``, a Cargo ``[[bin]]``, a pyproject
       ``[project.scripts]`` entry);
    1. any other program start (``kind`` in :data:`PROGRAM_START_KINDS`);
    2. everything else: routes, handlers, commands a framework registers,
       exports, scripts found by their shape.

    Read from the entry's kind alone (``entrypoint_kinds.kind_tie_rank``),
    never from its name, label or ``evidence_type``. Per ADR-0039 (ruling
    3 as amended), the order among ties is by what the
    entry IS; detection ``confidence`` measures how sure detection is and
    orders only after this.
    """
    return kind_tie_rank(ep.kind)


# --- Entrypoint provenance vocabularies (WI-rukam) -------------------
# The Entrypoint record mirrors Edge's provenance shape: a producer pass
# (``source``, analog of ``Edge.origin``) and an inference pathway
# (``evidence_type``, analog of ``Edge.evidence_type``), both nested under
# ``Entrypoint.meta``. These two frozensets are the single source of truth
# for the value spaces; ``Entrypoint.create`` validates against them and
# ``axis_meta_keys`` documents them under the ``entrypoint_meta`` axis.

# Producer passes that emit Entrypoints (the three functions below).
ENTRYPOINT_SOURCES: frozenset[str] = frozenset({
    "concept_detector",        # _detect_from_concepts (YAML-concept matches)
    "connectivity_fallback",   # _connectivity_fallback (no-patterns fallback)
    "script_module_detector",  # _detect_script_modules (TS/JS standalone)
})

# Inference pathways — aligns 1:1 with the spec §8/§9 confidence tiers.
ENTRYPOINT_EVIDENCE_TYPES: frozenset[str] = frozenset({
    "manifest_declared",       # 0.99 — package-manifest bin/scripts entry
    "framework_pattern",       # framework decorator/base-class/usage match
    "structural",              # main-guard, shebang, filename, import-graph
    "language_convention",     # main()/test functions/library exports
    "naming_heuristic",        # *Controller/*Handler/cmd_* name patterns
    "connectivity_heuristic",  # 0.50 — out-degree fallback
})


def _entrypoint_id(kind: "EntrypointKind", symbol_id: str, label: str) -> str:
    """Content-hash identity for an Entrypoint record (WI-rukam).

    A pure function of (kind, symbol_id, label) — the record's identity,
    NOT its confidence (a ranking value). Mirrors ``Edge``'s
    ``edge:sha256:<16hex>`` id shape with an ``entrypoint:`` namespace.
    """
    payload = f"{kind.value}:{symbol_id}:{label}"
    return "entrypoint:sha256:" + hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass
class Entrypoint:
    """A detected entrypoint in the codebase.

    Attributes:
        symbol_id: ID of the symbol that is an entrypoint.
        kind: Type of entrypoint detected.
        confidence: Detection reliability (0.0-1.0) — how sure the detector
            is that this symbol IS an entrypoint. NOT a prominence value;
            the ranking boosts/penalties live on ``rank_score`` (ADR-0039
            ruling 3).
        rank_score: Ranking prominence (0.0-1.0). Initializes from
            ``confidence`` and accumulates the multiplicative penalties,
            library-export demotion, and degree boosts (ADR-0039 ruling 3).
            Entrypoint ordering + the ``MIN_ENTRYPOINT_CONFIDENCE`` filter
            key on this; it equals ``confidence`` until
            :func:`detect_entrypoint_candidates` applies those adjustments.
        label: Human-readable label for the entrypoint.
        meta: Provenance dict mirroring ``Edge.meta`` (WI-rukam). Carries
            ``id`` (auto-stamped content hash), and — when built via
            :meth:`create` — ``source`` (producer pass) and
            ``evidence_type`` (inference pathway). Keys are registered on
            the ``entrypoint_meta`` axis in :mod:`hypergumbo_core.axis_meta_keys`.
    """

    symbol_id: str
    kind: EntrypointKind  # axis: entrypoint-kind (ADR-0063; role per entrypoint_kinds)
    confidence: float
    label: str
    meta: dict = field(default_factory=dict)
    rank_score: Optional[float] = None

    def __post_init__(self) -> None:
        # ``id`` is a pure function of (kind, symbol_id, label); stamp it
        # unconditionally so EVERY Entrypoint — including those built
        # directly (e.g. in tests) rather than via ``create`` — carries a
        # stable identity. ``setdefault`` lets a caller pre-seed it.
        self.meta.setdefault("id", _entrypoint_id(self.kind, self.symbol_id, self.label))
        # ``rank_score`` starts at the detection ``confidence``; the ranking
        # adjustments are applied to it later (ADR-0039 ruling 3).
        if self.rank_score is None:
            self.rank_score = self.confidence

    @classmethod
    def create(
        cls,
        symbol_id: str,
        kind: EntrypointKind,
        confidence: float,
        label: str,
        *,
        source: str,
        evidence_type: str,
    ) -> "Entrypoint":
        """Build an Entrypoint with full provenance (WI-rukam).

        ``source`` and ``evidence_type`` are validated against
        :data:`ENTRYPOINT_SOURCES` / :data:`ENTRYPOINT_EVIDENCE_TYPES`
        (mirroring ``Edge.create``'s access-mode validation) so a typo'd
        pathway is a construction-time error, not a silent free-text leak.
        The ``id`` is stamped by ``__post_init__``.
        """
        if source not in ENTRYPOINT_SOURCES:
            raise ValueError(
                f"Entrypoint source={source!r} not in "
                f"{sorted(ENTRYPOINT_SOURCES)}"
            )
        if evidence_type not in ENTRYPOINT_EVIDENCE_TYPES:
            raise ValueError(
                f"Entrypoint evidence_type={evidence_type!r} not in "
                f"{sorted(ENTRYPOINT_EVIDENCE_TYPES)}"
            )
        return cls(
            symbol_id=symbol_id,
            kind=kind,
            confidence=confidence,
            label=label,
            meta={"source": source, "evidence_type": evidence_type},
        )

    def to_dict(self) -> dict:
        """Serialize to dictionary."""
        return {
            "symbol_id": self.symbol_id,
            "kind": self.kind.value,
            "confidence": self.confidence,
            "rank_score": self.rank_score,
            "label": self.label,
            "meta": dict(self.meta),
        }


# Priority order for disambiguating app_bootstrap framework labels.
# When multiple frameworks match the same bootstrap call (e.g., both React
# and Solid match bare createRoot()), we prefer the more specific framework.
# React is deprioritized because its patterns match Solid.js function names
# (createRoot, hydrateRoot) — Solid uses the same names for different APIs.
# Frameworks earlier in this list win over those later.
_BOOTSTRAP_FRAMEWORK_PRIORITY: list[str] = [
    "solid",    # Solid's createRoot/render are always Solid-specific
    "svelte",   # Svelte's mount/hydrate are Svelte-specific
    "vue",      # Vue's createApp is Vue-specific
    "react",    # React patterns overlap with Solid (createRoot, hydrateRoot)
]


def _pick_best_bootstrap_framework(concepts: list[dict]) -> str:
    """Pick the best framework label when multiple claim app_bootstrap.

    When a symbol has app_bootstrap concepts from multiple frameworks (e.g.,
    both React and Solid match bare createRoot()), this function picks the
    most appropriate one based on framework priority.

    Args:
        concepts: The symbol's concept list (meta.concepts).

    Returns:
        Best framework name, or empty string if no app_bootstrap concepts.
    """
    bootstrap_fws: list[str] = []
    for c in concepts:
        if not isinstance(c, dict):
            continue
        if c.get("concept") == "app_bootstrap":
            fw = c.get("framework", "")
            if fw:
                bootstrap_fws.append(fw)

    if not bootstrap_fws:
        return ""
    if len(bootstrap_fws) == 1:
        return bootstrap_fws[0]

    # Multiple frameworks claim app_bootstrap — pick by priority
    fw_set = set(bootstrap_fws)
    for fw in _BOOTSTRAP_FRAMEWORK_PRIORITY:
        if fw in fw_set:
            return fw

    # Fallback: return first framework found
    return bootstrap_fws[0]


#: Detection confidence of a ``main_function`` match, per language: how
#: often a match is really where a program starts. main-functions.yaml
#: matches by name, symbol kind and language only (Go and Haskell also by
#: package or module), so what it can get wrong is the rest of the
#: language's rule. Each value comes from a census that read the source of
#: every definition the pattern matches on the local corpora: the share of
#: right matches, counting as wrong every match not shown to be right,
#: mapped DOWN to the tier grid (0.95, 0.90, ..., 0.50) and capped at 0.95,
#: since 0.99 is for a declaration (counts: WI-fupap). What a right match
#: is, per language:
#:
#: - c, cpp: a file-scope ``main`` is the hosted program's start; the wrong
#:   matches are code inside string literals or comments, or a ``main``
#:   indented under ``#if``.
#: - csharp: ``static Main``.
#: - go: a ``main`` in ``package main``, which the pattern requires, so a
#:   ``func main(cmd, args)`` cobra callback in a library package or a
#:   vendored tool renamed into one does not match.
#: - java: ``static main(String[])`` (and JEP 512 instance mains); wrong for
#:   builder or CLI-framework methods named ``main``.
#: - kotlin: a top-level ``fun main``.
#: - scala: ``def main(args: Array[String])``.
#: - rust: ``fn main`` at the root of a binary crate, a compile-test program,
#:   a meson case or a cargo script; wrong in a library module.
#: - python, 0.90: the language does not make the name special: right when
#:   the module calls it under the ``__main__`` guard or a manifest names
#:   it; wrong for helpers and FastAPI route handlers named ``main``.
#: - haskell: a ``main`` in module ``Main``, which the pattern requires.
#:
#: A language not listed has no census value and keeps
#: :data:`MAIN_FUNCTION_UNMEASURED_CONFIDENCE`: swift (the corpora hold no
#: top-level ``func main``), dart and zig (too few files), and erlang, whose
#: pattern is ``main/1`` (the analyzer names a function ``name/arity``) and
#: matches too few definitions in the corpora to set a value.
MAIN_FUNCTION_CONFIDENCE: Mapping[str, float] = {
    "c": 0.95,
    "cpp": 0.95,
    "csharp": 0.95,
    "go": 0.95,
    "java": 0.95,
    "kotlin": 0.95,
    "scala": 0.95,
    "rust": 0.95,
    "python": 0.90,
    "haskell": 0.95,
}

#: A ``main_function`` match in a language the census did not measure. Not a
#: measured detection rate: 0.80 places a main below the framework patterns,
#: a ranking reason, and stays only until a census of the language
#: replaces it.
MAIN_FUNCTION_UNMEASURED_CONFIDENCE: float = 0.80


def main_function_confidence(language: Optional[str]) -> float:
    """Detection confidence of a convention ``main`` in ``language``."""
    return MAIN_FUNCTION_CONFIDENCE.get(language or "", MAIN_FUNCTION_UNMEASURED_CONFIDENCE)


def _ws_route_label(path: str, framework: str = "") -> str:
    """Label for a WebSocket entrypoint (WI-kuvig/WI-lomoz).

    Path-bearing WS routes (e.g. Starlette ``WebSocketRoute("/ws", ...)``) get
    a ``"WS <path>"`` label — parallel to the HTTP ``"HTTP <method> <path>"``
    shape — so the handler-concept entrypoint and the minted route-symbol
    entrypoint for the same route collapse to one in the label-dedup pass.
    Pathless concept handlers (NestJS gateways, etc.) keep the framework label
    and are not collapsed.
    """
    if path:
        return f"WS {path}"
    if framework:
        return f"{framework.title()} WebSocket handler"
    return "WebSocket handler"


#: The label of a ``main_guard`` entry by the guard's language (the concept's
#: ``framework``): Python's ``if __name__ == "__main__":`` and Babashka's
#: ``(when (= *file* (System/getProperty "babashka.file")) ...)`` are one
#: construct, a module that runs its code only when run as the program.
_MAIN_GUARD_LABELS: Mapping[str, str] = {
    "python": "Python script (if __name__ == '__main__')",
    "babashka": "Babashka script (when (= *file* (System/getProperty \"babashka.file\")))",
}


def _detect_from_concepts(symbols: List[Symbol]) -> List[Entrypoint]:
    """Detect entrypoints from semantic concept metadata.

    Semantic entry detection (ADR-3aaa): the FRAMEWORK_PATTERNS phase
    enriches symbols with concept metadata (meta.concepts) based on YAML pattern
    matching. This function checks for entrypoint-worthy concepts and maps them
    to EntrypointKind values.

    Benefits:
    - YAML-driven: All detection is data-driven, not hardcoded
    - Eliminates false positives (e.g., React Router files won't have route concepts)
    - Framework-aware detection (concepts include framework info)

    Detected concepts (framework patterns, confidence=0.95):
    - "route" -> HTTP_ROUTE (HTTP endpoint handler)
    - "route_handler" -> HTTP_ROUTE (a handler the framework reaches through a
      base class or a verb-named method: flask-restful, falcon, nex,
      http.server, servlets; WI-losij. A symbol also carrying "route" is one
      entrypoint, labelled by the route; confidence=0.90)
    - "controller" -> CONTROLLER (request handler class/method)
    - "task" -> BACKGROUND_TASK (async/background job)
    - "scheduled_task" -> SCHEDULED_TASK (cron/periodic job)
    - "websocket_handler" -> WEBSOCKET_HANDLER (WebSocket event handler)
    - "websocket_gateway" -> WEBSOCKET_HANDLER (NestJS WebSocket gateway)
    - "middleware" -> MIDDLEWARE_HANDLER (HTTP middleware handler)
    - "event_handler" -> EVENT_HANDLER (event/message handler)
    - "error_handler" -> ERROR_HANDLER (HTTP / middleware exception handler)
    - "form" -> FORM (framework-reflected form class; confidence=0.90)
    - "serializer" -> SERIALIZER (framework-reflected serializer/DTO class;
      confidence=0.90)
    - "command" -> CLI_COMMAND (CLI command handler)
    - "liveview" -> CONTROLLER (Phoenix LiveView - real-time UI)
    - "graphql_resolver" -> GRAPHQL_SERVER (GraphQL resolver)
    - "graphql_schema" -> GRAPHQL_SERVER (GraphQL schema definition)
    - "lifecycle_hook" -> ANDROID_ACTIVITY/ANDROID_APPLICATION/CONTROLLER (Android lifecycle)
    - "go_http_handler" -> GO_HANDLER (Go http.Handler ServeHTTP; confidence=0.90)
    - "ipc_handler" -> EVENT_HANDLER (Electron ipcMain / Tauri command
      handler; confidence=0.90)
    - "servlet" -> CONTROLLER (Scalatra servlet or filter; confidence=0.90)

    Detected concepts (generic entrypoint, confidence=0.90):
    - "entrypoint" -> ELECTRON_MAIN (electron) / MAIN_FUNCTION (others: a
      framework type the runtime starts as the program, IOApp, ZIOApp,
      SwiftUI App, an app delegate)
    - "application" -> HOSTED_APPLICATION (an application object a server or
      runtime hosts: Flask / FastAPI app, Tornado / aiohttp / Roda app class)
    - "top_module" -> HOSTED_APPLICATION (a Verilog module nothing
      instantiates)
    - "api_bridge" / "preload_script" -> ELECTRON_PRELOAD (the preload FILE:
      a contextBridge exposure in it, or a window's literal
      webPreferences.preload path naming it)
    - "app_bootstrap" -> SPA_BOOTSTRAP (createRoot, ReactDOM.render, hydrateRoot)

    Detected concepts (language conventions, confidence=0.80):
    - "main_function" -> MAIN_FUNCTION (function target: Go, Java, Python, C,
      etc.; confidence per language, ``main_function_confidence``)
    - "main_guard" -> MAIN_GUARD (file target: Python `if __name__ == "__main__"`
      with no separate main(); WI-tuvun — kind disambiguates target from
      MAIN_FUNCTION)
    - "test_function" -> TEST_FUNCTION (pytest, JUnit, Go testing, etc.)
    - "benchmark_function" -> TEST_FUNCTION (Go Benchmark*, Rust #[bench])
    - "example_function" -> TEST_FUNCTION (Go Example*)

    Args:
        symbols: All symbols with potential concept metadata.

    Returns:
        List of entrypoints detected via semantic concepts.
    """
    entrypoints = []

    for sym in symbols:
        if not sym.meta:
            continue
        concepts = sym.meta.get("concepts", [])
        if not concepts:
            continue

        # Track which entry kinds we've added to avoid duplicates per symbol
        added_kinds: set[EntrypointKind] = set()

        for concept in concepts:
            if not isinstance(concept, dict):
                continue

            concept_type = concept.get("concept")
            framework = concept.get("framework", "")

            # Route concept -> HTTP_ROUTE (or WEBSOCKET_HANDLER when the
            # route's method is the synthetic "WS" marker — WI-kuvig: a
            # WebSocket route is not an HTTP route; meta.http_method="WS" is
            # retained on the symbol, only the entrypoint kind changes).
            if concept_type == "route":
                # Method/path come from routes.py::route_of, which is
                # marker-first: on a framework_role="route" symbol the
                # meta-level route_path/http_method win; otherwise the route
                # concept dict supplies them. Rails routes carry method/path
                # only at meta level, so without the marker read every one
                # would get the same generic "HTTP route" label and the label
                # dedup in detect_entrypoint_candidates would collapse them
                # to one (WI-kilal).
                info = route_of(sym)
                protocol = info["protocol"]
                method = method_token(info) or ""
                path = info["path"] or ""
                # Suppress false-positive route classification on frontend
                # UI code (WI-ronik).  React/Vue/Angular component event
                # handlers syntactically resemble Express route handlers
                # but are not server-side routes.
                confidence = 0.95
                if _is_frontend_file(sym):
                    confidence = 0.05  # Below MIN_ENTRYPOINT_CONFIDENCE
                if protocol == "websocket":
                    if EntrypointKind.WEBSOCKET_HANDLER in added_kinds:
                        continue
                    entrypoints.append(Entrypoint.create(
                        symbol_id=sym.id,
                        kind=EntrypointKind.WEBSOCKET_HANDLER,
                        confidence=confidence,
                        label=_ws_route_label(path, concept.get("framework", "")),
                        source="concept_detector",
                        evidence_type="framework_pattern",
                    ))
                    added_kinds.add(EntrypointKind.WEBSOCKET_HANDLER)
                    continue
                if EntrypointKind.HTTP_ROUTE in added_kinds:
                    continue
                if method and path:
                    label = f"HTTP {method.upper()} {path}"
                elif method:
                    label = f"HTTP {method.upper()} route"
                elif path:
                    label = f"HTTP route {path}"
                else:
                    label = "HTTP route"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.HTTP_ROUTE,
                    confidence=confidence,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.HTTP_ROUTE)

            # A handler the framework reaches through a BASE CLASS or a
            # verb-named method -> HTTP_ROUTE (WI-losij). flask-restful
            # (get/post on a Resource), falcon (on_get), nex, http.server
            # (do_GET on a BaseHTTPRequestHandler) and the servlet API
            # (doGet on an HttpServlet) emit ``route_handler``. Mapping it
            # makes such a handler a request-ingress entrypoint, so
            # verify-claims' unseeded-ingress withhold (WI-fuzik) covers
            # it. A symbol that also carries ``route`` is left to
            # that arm (whichever order the concepts come in), so it is one
            # entrypoint labelled by its method and path. The frontend-file
            # suppression is the ``route`` arm's.
            elif concept_type == "route_handler":
                if EntrypointKind.HTTP_ROUTE in added_kinds or any(
                    isinstance(c, dict) and c.get("concept") == "route"
                    for c in concepts
                ):
                    continue
                confidence = 0.90
                if _is_frontend_file(sym):
                    confidence = 0.05  # Below MIN_ENTRYPOINT_CONFIDENCE
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.HTTP_ROUTE,
                    confidence=confidence,
                    label=f"HTTP handler: {sym.name}",
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.HTTP_ROUTE)

            # Controller concept -> CONTROLLER
            elif concept_type == "controller":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} controller"
                else:
                    label = "Controller"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

            # Task concept -> BACKGROUND_TASK
            elif concept_type == "task":
                if EntrypointKind.BACKGROUND_TASK in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} task"
                else:
                    label = "Background task"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.BACKGROUND_TASK,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.BACKGROUND_TASK)

            # Scheduled task concept -> SCHEDULED_TASK
            elif concept_type == "scheduled_task":
                if EntrypointKind.SCHEDULED_TASK in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} scheduled task"
                else:
                    label = "Scheduled task"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.SCHEDULED_TASK,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.SCHEDULED_TASK)

            # WebSocket handler concepts -> WEBSOCKET_HANDLER
            elif concept_type in ("websocket_handler", "websocket_gateway"):
                if EntrypointKind.WEBSOCKET_HANDLER in added_kinds:
                    continue
                # Path-bearing WS routes (Starlette WebSocketRoute) get a
                # "WS <path>" label so they dedup with the minted route
                # symbol; pathless handlers (NestJS gateways) keep the
                # framework label (WI-kuvig/WI-lomoz).
                ws_path = concept.get("path", "") or sym.meta.get("route_path", "")
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.WEBSOCKET_HANDLER,
                    confidence=0.95,
                    label=_ws_route_label(ws_path, framework),
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.WEBSOCKET_HANDLER)

            # Middleware concept -> MIDDLEWARE_HANDLER
            # Middleware intercepts HTTP requests/responses and is a
            # primary entry point in web frameworks (Express, Koa, Vapor,
            # Hummingbird, Django, etc.)
            elif concept_type == "middleware":
                if EntrypointKind.MIDDLEWARE_HANDLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} middleware"
                else:
                    label = "HTTP middleware"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.MIDDLEWARE_HANDLER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.MIDDLEWARE_HANDLER)

            # Event handler concept -> EVENT_HANDLER
            elif concept_type == "event_handler":
                if EntrypointKind.EVENT_HANDLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} event handler"
                else:
                    label = "Event handler"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.EVENT_HANDLER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.EVENT_HANDLER)

            # Error handler concept -> ERROR_HANDLER (WI-gudob):
            # HTTP / middleware exception handlers are invoked by the framework
            # when a route handler raises; the call graph never sees those
            # invocations, so every decorator-registered error handler
            # (@app.errorhandler, @app.exception_handler, app.use(errorMid),
            # rescue_from, #[catch(…)], etc.) would look dead. Classifying it
            # as a framework-invoked entrypoint makes the bodies reachable
            # from dead-code analysis uniformly across every framework that
            # emits the concept, without needing per-framework dispatch logic.
            elif concept_type == "error_handler":
                if EntrypointKind.ERROR_HANDLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} error handler"
                else:
                    label = "Error handler"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.ERROR_HANDLER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.ERROR_HANDLER)

            # Form concept -> FORM (WI-gudob):
            # Framework-reflected form classes (Django Form/ModelForm,
            # Flask-WTF FlaskForm, Laminas Form/Fieldset, FuelPHP Fieldset,
            # CakePHP Form, Laravel FormRequest, Symfony AbstractType, Yii
            # Model-as-form, Pyramid Colander schemas, Rails Form, Remix /
            # SvelteKit form-action modules). The framework instantiates the
            # form class from request data and reflectively calls
            # is_valid() / save() / authorize() / clean() / rules() — the
            # class body therefore looks dead to the static call graph even
            # when wired into a reachable route. Classifying the form class
            # itself as an entrypoint restores its reachability at class
            # level; internal method dispatch (form.clean_FIELD / form.save)
            # is not handled here, because each framework names its
            # reflective methods differently.
            elif concept_type == "form":
                if EntrypointKind.FORM in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} form"
                else:
                    label = "Form"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.FORM,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.FORM)

            # Serializer concept -> SERIALIZER (WI-gudob):
            # Framework-reflected serializer / DTO classes (Django REST
            # Framework Serializer / ModelSerializer, Marshmallow Schema and
            # SQLAlchemySchema, Grape Entity, Laravel JsonResource /
            # ResourceCollection, Litestar AbstractDTO / DTOData, ...).
            # The framework instantiates the class from a model / payload
            # and reflectively calls a serialize-like method
            # (``to_representation``, ``dump``, ``to_internal_value``,
            # ``toArray``, ``exposure``) — the class body therefore looks
            # dead to the static call graph even when wired into a
            # reachable route. Classifying the serializer class itself as
            # an entrypoint restores its reachability at class level;
            # per-method dispatch (``to_representation`` → field methods)
            # is not handled here, because each framework names its
            # reflective methods differently.
            elif concept_type == "serializer":
                if EntrypointKind.SERIALIZER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} serializer"
                else:
                    label = "Serializer"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.SERIALIZER,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.SERIALIZER)

            # Command concept -> CLI_COMMAND
            elif concept_type == "command":
                if EntrypointKind.CLI_COMMAND in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} command"
                else:
                    label = "CLI command"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CLI_COMMAND,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.CLI_COMMAND)

            # A package's declared executables -> PACKAGE_EXECUTABLE (a
            # program start; highest confidence).
            # npm_bin: package.json "bin" entries
            # cargo_binary: Cargo.toml [[bin]] entries
            # pyproject_script: pyproject.toml [project.scripts] entries
            # Not CLI_COMMAND, which is a framework subcommand's kind: the
            # kind itself says the manifest declared it (history: SCHEMA_VERSION
            # 0.22.0).
            elif concept_type in ("npm_bin", "cargo_binary", "pyproject_script"):
                if EntrypointKind.PACKAGE_EXECUTABLE in added_kinds:
                    continue
                if concept_type == "npm_bin":
                    label = f"npm CLI: {sym.name}"
                elif concept_type == "cargo_binary":
                    label = f"Cargo binary: {sym.name}"
                else:
                    label = f"Python CLI: {sym.name}"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.PACKAGE_EXECUTABLE,
                    confidence=0.99,  # Declared in manifest - highest confidence
                    label=label,
                    source="concept_detector",
                    evidence_type="manifest_declared",
                ))
                added_kinds.add(EntrypointKind.PACKAGE_EXECUTABLE)

            # LiveView concept -> CONTROLLER (real-time UI is an entry point)
            elif concept_type == "liveview":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue
                label = "Phoenix LiveView"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

            # GraphQL concepts -> GRAPHQL_SERVER
            elif concept_type in ("graphql_resolver", "graphql_schema"):
                if EntrypointKind.GRAPHQL_SERVER in added_kinds:
                    continue
                if concept_type == "graphql_resolver":
                    label = "GraphQL resolver"
                else:
                    label = "GraphQL schema"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.GRAPHQL_SERVER,
                    confidence=0.95,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.GRAPHQL_SERVER)

            # Lifecycle hook concept -> ANDROID_ACTIVITY or ANDROID_APPLICATION
            # (ADR-3aaa pattern-based Android detection)
            elif concept_type == "lifecycle_hook":
                # Determine the specific Android entrypoint kind from matched_parent_base_class
                matched_base = concept.get("matched_parent_base_class", "")
                if matched_base in (
                    "Activity", "NativeActivity", "AppCompatActivity",
                    "FragmentActivity", "ComponentActivity", "ListActivity",
                    "PreferenceActivity",
                ):
                    if EntrypointKind.ANDROID_ACTIVITY in added_kinds:
                        continue
                    # Extract class name from qualified method name
                    parts = sym.name.rsplit(".", 1)
                    class_name = parts[0] if len(parts) == 2 else sym.name
                    entrypoints.append(Entrypoint.create(
                        symbol_id=sym.id,
                        kind=EntrypointKind.ANDROID_ACTIVITY,
                        confidence=0.95,
                        label=f"Android Activity ({class_name})",
                        source="concept_detector",
                        evidence_type="framework_pattern",
                    ))
                    added_kinds.add(EntrypointKind.ANDROID_ACTIVITY)
                elif matched_base in ("Application", "MultiDexApplication"):
                    if EntrypointKind.ANDROID_APPLICATION in added_kinds:
                        continue  # pragma: no cover - defensive deduplication
                    parts = sym.name.rsplit(".", 1)
                    class_name = parts[0] if len(parts) == 2 else sym.name
                    entrypoints.append(Entrypoint.create(
                        symbol_id=sym.id,
                        kind=EntrypointKind.ANDROID_APPLICATION,
                        confidence=0.95,
                        label=f"Android Application ({class_name})",
                        source="concept_detector",
                        evidence_type="framework_pattern",
                    ))
                    added_kinds.add(EntrypointKind.ANDROID_APPLICATION)
                # For Fragment, Service, BroadcastReceiver, ContentProvider - use CONTROLLER
                elif matched_base in (
                    "Fragment", "Service", "IntentService", "JobService",
                    "BroadcastReceiver", "ContentProvider",
                ):
                    if EntrypointKind.CONTROLLER in added_kinds:
                        continue  # pragma: no cover - defensive deduplication
                    parts = sym.name.rsplit(".", 1)
                    class_name = parts[0] if len(parts) == 2 else sym.name
                    entrypoints.append(Entrypoint.create(
                        symbol_id=sym.id,
                        kind=EntrypointKind.CONTROLLER,
                        confidence=0.95,
                        label=f"Android {matched_base} ({class_name})",
                        source="concept_detector",
                        evidence_type="framework_pattern",
                    ))
                    added_kinds.add(EntrypointKind.CONTROLLER)

            # Language-level main() function concept -> MAIN_FUNCTION
            # (ADR-3aaa YAML-based language convention patterns)
            elif concept_type == "main_function":
                if EntrypointKind.MAIN_FUNCTION in added_kinds:
                    continue
                # Derive label from symbol's language
                lang = sym.language.title() if sym.language else "Unknown"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.MAIN_FUNCTION,
                    confidence=main_function_confidence(sym.language),
                    label=f"{lang} main()",
                    source="concept_detector",
                    evidence_type="language_convention",
                ))
                added_kinds.add(EntrypointKind.MAIN_FUNCTION)

            # INV-tajap: shell_script concept -> SHELL_SCRIPT
            # Bash/sh script (shebang line or .sh/.bash file extension).
            # Stamped on the file-kind Symbol by the bash analyzer; every
            # such file is treated as an executable entry point because the
            # bash analyzer's file-discovery criterion (find_bash_files)
            # already requires either a shebang or a known shell extension.
            elif concept_type == "shell_script":
                if EntrypointKind.SHELL_SCRIPT in added_kinds:
                    continue
                # The label points at the script path so consumers can
                # distinguish multiple bash entrypoints in the same repo.
                script_path = sym.path or sym.name
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.SHELL_SCRIPT,
                    confidence=0.85,  # Structural pattern, same tier as main_guard
                    label=f"Shell script ({script_path})",
                    source="concept_detector",
                    evidence_type="structural",
                ))
                added_kinds.add(EntrypointKind.SHELL_SCRIPT)

            # html_entry concept -> HTML_ENTRY (INV-tajap)
            # SPA root / convention-named index.html that bootstraps a JS
            # bundle. Stamped on the file-kind Symbol by the HTML analyzer
            # when the filename matches ``index.html`` (case-insensitive).
            elif concept_type == "html_entry":
                if EntrypointKind.HTML_ENTRY in added_kinds:
                    continue
                html_path = sym.path or sym.name
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.HTML_ENTRY,
                    confidence=0.85,  # Structural pattern, same tier as shell_script
                    label=f"HTML entry ({html_path})",
                    source="concept_detector",
                    evidence_type="structural",
                ))
                added_kinds.add(EntrypointKind.HTML_ENTRY)

            # Main guard concept -> MAIN_GUARD (WI-tuvun)
            # Structural entrypoint: Python's `if __name__ == "__main__":`
            # or Babashka's `babashka.file` check (_MAIN_GUARD_LABELS).
            # Distinct from MAIN_FUNCTION: the guard marks a FILE node
            # (module-as-script), not a callable. When this symbol already
            # emitted a MAIN_FUNCTION (a named main() on the same symbol), the
            # guard is redundant and skipped; the cross-symbol case (guard on
            # the file node, main() on the function node) is deduped in the
            # INV-hosuh post-pass below.
            elif concept_type == "main_guard":
                if EntrypointKind.MAIN_FUNCTION in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.MAIN_GUARD,
                    confidence=0.85,  # Structural pattern (higher than naming heuristic)
                    label=_MAIN_GUARD_LABELS.get(
                        concept.get("framework", ""), _MAIN_GUARD_LABELS["python"],
                    ),
                    source="concept_detector",
                    evidence_type="structural",
                ))
                added_kinds.add(EntrypointKind.MAIN_GUARD)

            # Library export concept -> LIBRARY_EXPORT
            # (ADR-3aaa library public API detection)
            # Exports from index files (index.ts, index.js) are treated as library
            # entry points since they define the public API surface.
            elif concept_type == "library_export":
                if EntrypointKind.LIBRARY_EXPORT in added_kinds:
                    continue
                # A library_export entrypoint must be part of the package's
                # PUBLIC API — externally importable (WI-pikib). The concept
                # detector also fires on non-public symbols such as a nested
                # private closure (`fold_string_interpolation._sub`, the
                # callback passed to `re.sub`) that no consumer can import.
                # The canonical `Symbol.visibility` axis (INV-jusot; computed
                # in finalize step 7b, which runs before entrypoint detection
                # — see commands.survey.run_survey) rejects those; it is used rather than
                # the is_exported heuristic. A None visibility (uncomputed /
                # legacy map) is left permissive so a genuine export is never
                # suppressed on a missing signal.
                if sym.visibility is not None and sym.visibility != "public":
                    continue
                export_name = concept.get("export_name", sym.name)
                # Handle is_default as bool or string "true"/"false"
                is_default_raw = concept.get("is_default", False)
                is_default = is_default_raw is True or is_default_raw == "true"
                if is_default:
                    label = "Library default export"
                else:
                    label = f"Library export: {export_name}"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.LIBRARY_EXPORT,
                    confidence=0.75,  # Lower than routes, similar to main()
                    label=label,
                    source="concept_detector",
                    evidence_type="language_convention",
                ))
                added_kinds.add(EntrypointKind.LIBRARY_EXPORT)

            # Go encoding callbacks (UnmarshalJSON, MarshalYAML, etc.).
            # These methods are dispatched reflectively by the encoding library
            # rather than called by name from anywhere in the codebase, so the
            # call-graph BFS would treat them as unreachable and dead-code-maybe
            # would report them as candidates. Marking them as LIBRARY_EXPORT
            # entrypoints makes them seeds for the BFS so they (and anything
            # they call) become reachable (WI-pimig).
            elif concept_type == "serialization_callback":
                if EntrypointKind.LIBRARY_EXPORT in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.LIBRARY_EXPORT,
                    confidence=0.80,  # Specific signature names → high confidence
                    label=f"Serialization callback: {sym.name}",
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.LIBRARY_EXPORT)

            # Go http.Handler implementation -> GO_HANDLER (WI-jonin). The
            # server calls ServeHTTP through the interface for every request
            # routed to the type, so it receives a request no call edge
            # carries: a request-ingress entrypoint. go-net-http.yaml
            # requires the request parameter.
            elif concept_type == "go_http_handler":
                if EntrypointKind.GO_HANDLER in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.GO_HANDLER,
                    confidence=0.90,
                    label=f"Go http.Handler: {sym.name}",
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.GO_HANDLER)

            # Naming-based heuristics (lowest confidence tier)
            # These are fallbacks when no explicit annotation/base class is found
            # (ADR-3aaa, naming-conventions.yaml)
            elif concept_type == "controller_by_name":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue  # Already detected via framework pattern
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.70,  # Naming heuristic - lowest tier
                    label=f"Controller (by name): {sym.name}",
                    source="concept_detector",
                    evidence_type="naming_heuristic",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

            elif concept_type == "handler_by_name":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue  # Handlers are treated as controllers
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.70,  # Naming heuristic - lowest tier
                    label=f"Handler (by name): {sym.name}",
                    source="concept_detector",
                    evidence_type="naming_heuristic",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

            # WI-nazir: broker / server lifecycle methods (Kafka-style).
            # ``BrokerServer.startup``, ``KafkaApis.handleProduceRequest``,
            # ``SocketServer.Acceptor.run``, etc. are surfaced as CONTROLLER
            # entrypoints so reverse-slice consumers can root analysis at the
            # broker request-dispatch surface, not just the outer ``Kafka.main``.
            elif concept_type == "broker_lifecycle_by_name":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.70,  # Naming heuristic - lowest tier
                    label=f"Server lifecycle (by name): {sym.name}",
                    source="concept_detector",
                    evidence_type="naming_heuristic",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

            elif concept_type == "service_by_name":
                # Services are not entrypoints by default, but we track
                # them for potential future use. Skip for now.
                pass

            # C subcommand functions (cmd_<name>) -> CLI_COMMAND
            # Common in git, systemd, busybox: function pointer dispatch
            # tables map string names to cmd_* handlers.
            elif concept_type == "command_by_name":
                if EntrypointKind.CLI_COMMAND in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CLI_COMMAND,
                    confidence=0.80,  # Naming convention - higher than generic
                    label=f"CLI command (by name): {sym.name}",
                    source="concept_detector",
                    evidence_type="naming_heuristic",
                ))
                added_kinds.add(EntrypointKind.CLI_COMMAND)

            # Test/benchmark concepts -> TEST_FUNCTION
            # Confidence is moderate (0.80) since test functions are real
            # entry points for test runners. The test-file penalty (0.1x)
            # applied later ensures they don't dominate --entry auto.
            elif concept_type in (
                "test_function", "benchmark_function", "example_function",
            ):
                if EntrypointKind.TEST_FUNCTION in added_kinds:
                    continue
                label_prefix = {
                    "test_function": "Test",
                    "benchmark_function": "Benchmark",
                    "example_function": "Example",
                }.get(concept_type, "Test")
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.TEST_FUNCTION,
                    confidence=0.80,
                    label=f"{label_prefix}: {sym.name}",
                    source="concept_detector",
                    evidence_type="language_convention",
                ))
                added_kinds.add(EntrypointKind.TEST_FUNCTION)

            # Generic entrypoint concept -> framework-specific or MAIN_FUNCTION
            # Emitted by electron.yaml's usage rows (app.whenReady, app.on /
            # app.once) and by the rows of a framework type the runtime
            # starts as the program: http4s.yaml (IOApp, IOApp.Simple),
            # zio.yaml (ZIOApp, ZIOAppDefault), swiftui.yaml (App and the two
            # app delegates). A hosted application object is
            # ``application`` and Verilog's top module is ``top_module``
            # (both HOSTED_APPLICATION, below). A CLI parse call or a server
            # start call (fire.Fire, argparse.ArgumentParser, kong.Parse,
            # OptionParser, Http().newServerAt) emits no concept: a call
            # cannot be matched by a ``decorator:`` row (history: audit 0027).
            elif concept_type == "entrypoint":
                # Map to framework-specific kind when possible
                fw_lower = framework.lower() if framework else ""
                if fw_lower == "electron":
                    target_kind = EntrypointKind.ELECTRON_MAIN
                    label = "Electron app entrypoint"
                else:
                    target_kind = EntrypointKind.MAIN_FUNCTION
                    if framework:
                        label = f"{framework.title()} entrypoint"
                    else:
                        label = "App entrypoint"
                if target_kind in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=target_kind,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(target_kind)

            # SPA bootstrap concept -> SPA_BOOTSTRAP
            # Detected from react.yaml, solid.yaml, etc. patterns:
            # createRoot(), ReactDOM.render(), render(), hydrateRoot(),
            # createBrowserRouter().
            #
            # When multiple frameworks claim app_bootstrap for the same
            # symbol (e.g., both React and Solid match bare createRoot()),
            # disambiguate by preferring the more specific framework.
            elif concept_type == "app_bootstrap":
                if EntrypointKind.SPA_BOOTSTRAP in added_kinds:
                    continue
                best_fw = _pick_best_bootstrap_framework(concepts)
                if best_fw:
                    label = f"{best_fw.title()} app bootstrap"
                else:
                    label = "SPA bootstrap"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.SPA_BOOTSTRAP,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.SPA_BOOTSTRAP)

            # IPC handler concept -> EVENT_HANDLER
            # Used by electron.yaml (ipcMain.on/handle) and tauri.yaml
            # (#[tauri::command]). IPC handlers are cross-language entry
            # points analogous to HTTP routes.
            elif concept_type == "ipc_handler":
                if EntrypointKind.EVENT_HANDLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} IPC handler"
                else:
                    label = "IPC handler"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.EVENT_HANDLER,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.EVENT_HANDLER)

            # Electron preload script -> ELECTRON_PRELOAD (audit 0027,
            # WI-jilik). electron.yaml's usage rows stamp the preload FILE:
            # ``api_bridge`` for a contextBridge exposure in it,
            # ``preload_script`` for the file a window's literal
            # webPreferences.preload names. 0.90 like the other usage-keyed
            # Electron row; above the file's 0.80 script_module entry, which
            # the per-symbol dedup below therefore replaces.
            elif concept_type in ("api_bridge", "preload_script"):
                if EntrypointKind.ELECTRON_PRELOAD in added_kinds:
                    continue
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.ELECTRON_PRELOAD,
                    confidence=0.90,
                    label=f"Electron preload script ({sym.path or sym.name})",
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.ELECTRON_PRELOAD)

            # A hosted application -> HOSTED_APPLICATION (audit 0027).
            # ``application``: an application object a server
            # or runtime hosts and drives (flask.yaml / fastapi.yaml
            # ``app = Flask(...)`` variables, tornado.yaml / aiohttp.yaml /
            # roda.yaml / padrino.yaml / hummingbird.yaml base classes, ...).
            # ``top_module``: a Verilog module no instantiation names, which
            # a simulator or synthesis tool elaborates (verilog.py). Neither
            # starts a process, so neither is a program start: they rank
            # with routes (tie rank 2) and get no ``slice --entry auto``
            # boost. A framework type the runtime starts AS the program
            # (IOApp, ZIOApp, SwiftUI ``App``) carries ``entrypoint``
            # instead (MAIN_FUNCTION, above). The framework stays on the
            # symbol's concept and in the label, not in the kind (ADR-0027).
            elif concept_type in ("application", "top_module"):
                if EntrypointKind.HOSTED_APPLICATION in added_kinds:
                    continue
                if concept_type == "top_module":
                    label = f"{framework.title() if framework else 'HDL'} top module"
                elif framework:
                    label = f"{framework.title()} application"
                else:
                    label = "Hosted application"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.HOSTED_APPLICATION,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.HOSTED_APPLICATION)

            # Servlet concept -> CONTROLLER
            # Emitted by scalatra.yaml (extends ScalatraServlet/ScalatraFilter)
            # only. A Java HttpServlet's handler methods are ``route_handler``
            # (servlet.yaml, WI-losij), mapped above; nothing emits
            # ``servlet`` for Java.
            elif concept_type == "servlet":
                if EntrypointKind.CONTROLLER in added_kinds:
                    continue
                if framework:
                    label = f"{framework.title()} servlet"
                else:
                    label = "Servlet"
                entrypoints.append(Entrypoint.create(
                    symbol_id=sym.id,
                    kind=EntrypointKind.CONTROLLER,
                    confidence=0.90,
                    label=label,
                    source="concept_detector",
                    evidence_type="framework_pattern",
                ))
                added_kinds.add(EntrypointKind.CONTROLLER)

    # --- Pass 2: Direct route symbol detection ---
    # Go (and other analyzers) create route-marker symbols — kind="function"
    # with meta.framework_role="route" per the ADR-0027 fold — that carry route
    # metadata (route_path, http_method) directly in sym.meta rather than going
    # through YAML concept enrichment, so the concept pass above can miss
    # them; this pass reads the framework_role marker directly, as the routes
    # CLI command does.
    # Track existing route/websocket entrypoint symbol_ids to avoid duplicates.
    route_ep_ids = {
        ep.symbol_id for ep in entrypoints
        if ep.kind in (EntrypointKind.HTTP_ROUTE, EntrypointKind.WEBSOCKET_HANDLER)
    }

    for sym in symbols:
        if (sym.meta or {}).get("framework_role") != "route":
            continue
        if sym.id in route_ep_ids:
            continue
        info = route_of(sym)
        protocol = info["protocol"]
        method = method_token(info) or ""
        path = info["path"] or ""
        # A route whose transport is WebSocket is a WebSocket handler, not an
        # HTTP route (WI-kuvig). The transport lives in route_protocol,
        # normalized by route_of (INV-tibap); only the entrypoint kind
        # reflects it.
        if protocol == "websocket":
            entrypoints.append(Entrypoint.create(
                symbol_id=sym.id,
                kind=EntrypointKind.WEBSOCKET_HANDLER,
                confidence=0.90,  # Slightly lower than concept-enriched (0.95)
                label=_ws_route_label(path, info["framework"] or ""),
                source="concept_detector",
                evidence_type="framework_pattern",
            ))
            continue
        if method and path:
            label = f"HTTP {method.upper()} {path}"
        elif method:
            label = f"HTTP {method.upper()} route"
        elif path:
            label = f"HTTP route {path}"
        else:
            label = "HTTP route"
        entrypoints.append(Entrypoint.create(
            symbol_id=sym.id,
            kind=EntrypointKind.HTTP_ROUTE,
            confidence=0.90,  # Slightly lower than concept-enriched (0.95)
            label=label,
            source="concept_detector",
            evidence_type="framework_pattern",
        ))

    return entrypoints


def path_rank_penalties(sym: Symbol) -> list[float]:
    """The ranking's factors for where a symbol's code lives, in order.

    - x 0.1 test or test-support code: the BROAD ``paths.is_test_node``
      heuristic (mocks/, fakes/, fixtures/, testdata/, benches/,
      ``_test.<ext>``, ``spec_*``, test annotations), NOT the narrow
      supply-chain role flag ``Symbol.is_test_file`` (spec §14: test *code*
      only). The two are distinct-purpose predicates, not a coarse-vs-granular
      pair (META-bifif): swapping onto ``sym.is_test_file`` would stop
      deprioritizing mock / fixture / benchmark entrypoints. Re-evaluation
      trigger: if ``supply_chain.is_test`` is broadened to that support-code
      breadth, reconsider (guarded by
      test_support_dir_entrypoint_penalized_via_broad_path_heuristic;
      fundamental-concept audit KEEP verdict, WI-popok). x 0.1, not a
      modest 0.5: at 0.5 test mains stay high enough to dominate
      auto-slicing in repos where most mains are tests.
    - x 0.5 utility / example / docs files (``is_utility_file``):
      demonstration code.
    - x 0.3 vendored or derived code (supply-chain tier >= 3).

    Empty for production code. Three readers: the entry list's rank_score,
    the library-export demotion (only an entry with no factor says its
    language hosts an application) and ``slice --entry auto``'s score.
    """
    factors: list[float] = []
    if sym.path and is_test_node(sym.path, sym.meta):
        factors.append(0.1)
    if sym.path and is_utility_file(sym.path):
        factors.append(0.5)
    if sym.supply_chain_tier >= 3:
        factors.append(0.3)
    return factors


def go_build_ignored(sym: Symbol) -> bool:
    """True when ``sym``'s Go file is kept out of every build by ``ignore``.

    A file whose ``//go:build`` constraint (``meta.build_constraint``, set
    by the Go analyzer) requires the tag ``ignore`` is in no package build:
    it is a standalone program run with ``go run file.go``, by convention a
    code generator (podman's ``pkg/bindings/generator/generator.go``,
    forgejo's ``build/*.go``). Required means the tag stands alone or in a
    conjunction with no ``||``; ``!ignore`` does not count. The legacy
    ``// +build ignore`` line is not read (the analyzer records only
    ``//go:build``).
    """
    constraint = (sym.meta or {}).get("build_constraint")
    if not isinstance(constraint, str) or "||" in constraint:
        return False
    terms = constraint.replace("(", " ").replace(")", " ").split("&&")
    return any(term.strip() == "ignore" for term in terms)


def go_module_binary_name(module_path: str) -> str:
    """The name ``go build`` gives the binary of a module's root package.

    The last element of the module path, a major-version suffix (``/v2``)
    dropped: ``github.com/caddyserver/caddy/v2`` builds ``caddy``.
    """
    elements = module_path.strip("/").split("/")
    if len(elements) > 1 and re.fullmatch(r"v[0-9]+", elements[-1]):
        elements.pop()
    return elements[-1]


def builds_go_module_binary(package_dir: str, module_path: str) -> bool:
    """Whether the main package in ``package_dir`` builds the module's binary.

    ``package_dir`` is relative to the go.mod's directory (``""`` for the
    module root). Go names a main package's binary after the last element
    of its import path, so the binary named for the module is built by the
    module root's package or by a directory of that name (``cmd/caddy`` in
    ``github.com/caddyserver/caddy/v2``). Read from the toolchain's naming
    rule and the go.mod, never from a list of directory names.
    """
    package_dir = package_dir.strip("/")
    if not package_dir:
        return True
    return package_dir.rsplit("/", 1)[-1] == go_module_binary_name(module_path)


# All members are language-construct symbol kinds (ADR-0027, WI-jukav).
# Intentionally wider than ``ranking._CALLABLE_KINDS`` — connectivity-fallback
# entrypoints can legitimately be constructors (e.g., a service object's
# __init__ wires up dependencies and forms a real graph hub).
_CALLABLE_KINDS = frozenset({"function", "method", "constructor"})
_MAX_CONNECTIVITY_ENTRYPOINTS = 5


def _symbol_total_order(
    sym: Optional[Symbol], symbol_id: str,
) -> tuple[str, int, str, str]:
    """The last key of every entry order: path, start line, name, symbol id.

    Unique per symbol, so an order that ends with it depends neither on the
    order entries were detected in nor on the hash seed.
    """
    if sym is None:  # pragma: no cover - defensive: entrypoints are built from nodes
        return ("", 0, "", symbol_id)
    line = sym.span.start_line if sym.span is not None else 0
    return (sym.path or "", line, sym.name, symbol_id)


def _connectivity_fallback(
    nodes: List[Symbol],
    edges: List[Edge],
) -> List[Entrypoint]:
    """Select entrypoints based on outgoing edge count when no patterns match.

    This is a last-resort fallback for repos where no YAML pattern produces
    an entry that stays above the rank floor (e.g., repos in languages
    without any framework or convention patterns, a library whose only
    detected entries are tests).

    Only callable symbols (functions, methods, constructors) are considered,
    and no linker's stand-in for a call site: it has the kind ``function`` and
    edges out to every consumer of its topic, but nothing starts there.
    Confidence is set to 0.50, lower than any concept-based entrypoint, so
    these never outrank pattern-detected entries in mixed scenarios.

    Returns at most _MAX_CONNECTIVITY_ENTRYPOINTS entries, sorted by
    descending out-degree, equal out-degrees by the symbol's total order
    (path, start line, name, id).
    """
    # Count outgoing edges per symbol
    outgoing: dict[str, int] = defaultdict(int)
    for edge in edges:
        outgoing[edge.src] += 1

    # Filter to callable symbols with at least one outgoing edge
    candidates: list[tuple[Symbol, int]] = []
    for node in nodes:
        if node.kind not in _CALLABLE_KINDS or is_call_site_stand_in(node):
            continue
        out_count = outgoing.get(node.id, 0)
        if out_count > 0:
            candidates.append((node, out_count))

    if not candidates:
        return []

    # Out-degree descending, then the total order on the symbol, so which
    # callables of equal out-degree make the top N depends neither on node
    # order nor on the hash seed.
    candidates.sort(key=lambda x: (-x[1], *_symbol_total_order(x[0], x[0].id)))
    top = candidates[:_MAX_CONNECTIVITY_ENTRYPOINTS]

    entrypoints: List[Entrypoint] = []
    for sym, _out_count in top:
        lang = sym.language or "unknown"
        entrypoints.append(Entrypoint.create(
            symbol_id=sym.id,
            kind=EntrypointKind.CONNECTIVITY_BASED,
            confidence=0.50,
            label=f"High-connectivity {lang} {sym.kind}: {sym.name}",
            source="connectivity_fallback",
            evidence_type="connectivity_heuristic",
        ))

    return entrypoints


_SCRIPT_MODULE_LANGUAGES = frozenset({"typescript", "javascript"})


def _detect_script_modules(
    nodes: List[Symbol],
    edges: List[Edge],
) -> List[Entrypoint]:
    """Detect TS/JS standalone-script entrypoints (INV-tajap).

    A ``SCRIPT_MODULE`` entrypoint is a TS/JS file-kind Symbol that satisfies
    both:

    1. **No inbound ``imports`` edges** — no other file imports this one,
       so the file isn't a library module.
    2. **At least one outbound ``calls`` edge** — the file does work at
       module load (the proxy for "top-level executable code").

    Unlike SHELL_SCRIPT / HTML_ENTRY which derive from analyzer-stamped
    ``meta.concepts``, this rule needs the full edge set (inbound-imports
    can only be answered after every analyzer + linker has run), so the
    detection is called from ``detect_entrypoint_candidates`` instead of
    from ``_detect_from_concepts``.

    Confidence 0.80 (one tier below shell_script / html_entry / main_guard
    at 0.85, because the rule is a structural inference rather than a
    direct concept match).
    """
    # Precompute lookup sets so the per-symbol checks are O(1).
    inbound_import_dsts = {
        e.dst for e in edges if e.edge_type == "imports"
    }
    outbound_call_srcs = {
        e.src for e in edges if e.edge_type == "calls"
    }

    entrypoints: List[Entrypoint] = []
    for sym in nodes:
        if sym.kind != "file":
            continue
        if sym.language not in _SCRIPT_MODULE_LANGUAGES:
            continue
        if sym.id in inbound_import_dsts:
            continue  # someone imports this file → library module, not a script
        if sym.id not in outbound_call_srcs:
            continue  # no outbound calls → inert data, not executable code
        script_path = sym.path or sym.name
        entrypoints.append(Entrypoint.create(
            symbol_id=sym.id,
            kind=EntrypointKind.SCRIPT_MODULE,
            confidence=0.80,
            label=f"Script module ({script_path})",
            source="script_module_detector",
            evidence_type="structural",
        ))
    return entrypoints


# WI-batit: Maven/Gradle build-wrapper scripts. These are checked-in repo-root
# shell scripts that ARE executable entrypoints structurally, but are build
# tooling — never the developer-facing API surface a forward slice should seed
# from. Because they sit at the repo root at tier 1 (not a test/utility/vendor
# path), none of the ranking penalties in ``detect_entrypoint_candidates`` fire,
# and their large out-degree lets the connectivity boost lift their 0.85 base
# above real routes/controllers in ``slice --entry auto``. They are demoted
# explicitly (basename match, gated on SHELL_SCRIPT) so the real API surface wins.
_BUILD_WRAPPER_BASENAMES: frozenset[str] = frozenset({
    "mvnw", "mvnw.cmd", "gradlew", "gradlew.bat",
})


class _ExportsMapPackages:
    """Whether a JS/TS symbol's package declares an ``exports`` map.

    The package is Node's package scope: the nearest directory above the
    symbol's file holding a ``package.json``, not above ``repo_root``
    (``js_package_entry.nearest_package_root``); the field is read by
    ``js_package_entry.declares_exports_map``. One answer per directory, kept
    for this one detection call: the manifest is read once per package, and a
    later call reads the tree as it is then. Without ``repo_root`` there is no
    manifest to read and every answer is False (the plain demotion).
    """

    def __init__(self, repo_root: Optional[Path]) -> None:
        self._root = repo_root
        self._by_dir: dict[Path, bool] = {}

    def __call__(self, sym: Symbol) -> bool:
        if self._root is None or sym.language not in JS_TS_LANGUAGES or not sym.path:
            return False
        directory = (self._root / sym.path).parent
        answer = self._by_dir.get(directory)
        if answer is None:
            package = nearest_package_root(directory, stop=self._root)
            answer = package is not None and declares_exports_map(package)
            self._by_dir[directory] = answer
        return answer


def detect_entrypoint_candidates(
    nodes: List[Symbol],
    edges: List[Edge],
    repo_root: Optional[Path] = None,
) -> List[Entrypoint]:
    """Every entrypoint candidate, ranked, BEFORE the rank floor and the cap.

    :func:`detect_entrypoints` is this list floored and capped by
    :func:`apply_rank_floor_and_cap`. The survey writer calls the two halves
    itself, so ``request_ingress`` can list every request handler while
    ``entrypoints`` stays the ranked overview (WI-vumig).

    Detection sources (ADR-3aaa):
    1. Framework patterns (HTTP routes, CLI commands, controllers, etc.)
       - Confidence 0.95 for most (0.99 for a manifest-declared executable)
       - Detected via YAML patterns matching decorators, base classes, etc.
    2. Language conventions (main() functions)
       - Confidence per language (``MAIN_FUNCTION_CONFIDENCE``)
       - Detected via YAML patterns matching symbol name + kind + language

    Concept detection is YAML-driven via framework_patterns.py. Symbols are
    enriched with concept metadata during the FRAMEWORK_PATTERNS phase, and
    this function maps those concepts to entrypoint kinds. Route markers and
    TS/JS script modules are detected without concepts (see the module
    docstring).

    Ranking adjustments (applied to ``rank_score``, not ``confidence``):
    - Test files: 90% penalty (x 0.1, deprioritized not excluded)
    - Utility files: 50% penalty (x 0.5)
    - Vendor/external deps (tier >= 3): 70% penalty (x 0.3)
    - Connectivity: an additive boost of up to +0.25 for entrypoints with
      many outgoing edges (library exports up to +0.35 more by in-degree)

    Args:
        nodes: All symbols in the codebase (with concept metadata from enrichment).
        edges: All edges (used for connectivity boost).
        repo_root: The analysed tree, where the library-export demotion reads
            ``package.json`` files: a JS/TS package that declares ``exports``
            keeps its exports. None reads nothing (the plain demotion), so
            every caller with a tree passes it.

    Returns:
        List of detected entrypoints carrying both `confidence` (detection
        reliability) and `rank_score` (ranking prominence), sorted by
        `rank_score` descending — not by `confidence` (ADR-0039).
    """
    # Semantic detection from concept metadata (YAML patterns)
    # This includes both framework patterns (routes, commands) and
    # language conventions (main functions)
    entrypoints = _detect_from_concepts(nodes)

    # TS/JS standalone scripts need the edge set, so they are detected here
    # rather than via a concept handler (INV-tajap).
    entrypoints.extend(_detect_script_modules(nodes, edges))

    # Remove duplicates (same symbol detected by multiple strategies): keep
    # the MOST CONFIDENT entry per symbol, ties going to the earlier detector.
    # Choosing by detection confidence makes the chosen kind independent of
    # emission order and of the order concepts are listed on the symbol: the
    # concept pass runs before the route-marker pass, so keeping the first
    # emitted entry would let a 0.75 LIBRARY_EXPORT on a route marker beat
    # its 0.90 HTTP_ROUTE (INV-liraj).
    best_index: dict[str, int] = {}
    unique_entrypoints: List[Entrypoint] = []
    for ep in entrypoints:
        idx = best_index.get(ep.symbol_id)
        if idx is None:
            best_index[ep.symbol_id] = len(unique_entrypoints)
            unique_entrypoints.append(ep)
        elif ep.confidence > unique_entrypoints[idx].confidence:
            unique_entrypoints[idx] = ep

    # Deduplicate declaration vs definition entrypoints (C forward declarations).
    # Functions like cmd_add appear twice: once from builtin.h (declaration) and
    # once from builtin/add.c (definition). They have different symbol_ids so the
    # above dedup doesn't catch them. When both exist for the same symbol name,
    # keep only the definition (non-declaration).
    symbol_lookup: dict[str, Symbol] = {node.id: node for node in nodes}
    name_groups: dict[str, list[Entrypoint]] = defaultdict(list)
    for ep in unique_entrypoints:
        sym = symbol_lookup.get(ep.symbol_id)
        if sym:
            name_groups[sym.name].append(ep)
    deduped_entrypoints: List[Entrypoint] = []
    for _name, eps in name_groups.items():
        if len(eps) > 1:
            # Prefer non-declaration symbols over declarations
            non_decl = [
                ep for ep in eps
                if "declaration" not in (
                    _sym.modifiers
                    if (_sym := symbol_lookup.get(ep.symbol_id)) is not None
                    else []
                )
            ]
            deduped_entrypoints.extend(non_decl if non_decl else eps)
        else:
            deduped_entrypoints.extend(eps)
    unique_entrypoints = deduped_entrypoints

    # INV-hosuh + WI-tuvun: a module-level ``__main__`` guard and the main()
    # it runs are ONE program start. The guard (kind=MAIN_GUARD on the
    # file symbol, from the ``main_guard`` concept) and the main() function
    # (kind=MAIN_FUNCTION on a function symbol, from the ``main_function``
    # concept) both fire for a script that has both; the function is the
    # entry worth naming, so the guard is dropped when its file has a
    # MAIN_FUNCTION entry on a function. A guard with no such main
    # (__main__.py, or a guard beside an IOApp object) and every other
    # entry are kept.
    #
    # Keyed on that pair, not on a group of kinds: grouping every
    # program-start entry of a file and keeping only those on a function
    # would drop a MAIN_FUNCTION on a non-function (an IOApp object), an
    # electron_main or a package_executable from any file that also has a
    # ``def main()`` (history: audit 0027 B, WI-fasij).
    files_with_a_function_main = {
        sym.path for ep in unique_entrypoints
        if ep.kind is EntrypointKind.MAIN_FUNCTION
        and (sym := symbol_lookup.get(ep.symbol_id)) is not None
        and sym.kind == "function"
    }
    unique_entrypoints = [
        ep for ep in unique_entrypoints
        if not (ep.kind is EntrypointKind.MAIN_GUARD
                and symbol_lookup[ep.symbol_id].path in files_with_a_function_main)
    ]

    # The order keys after rank_score read the graph only, so they are built
    # once, here, for the route-label dedup and the final sort below.

    # Language dominance: prefer entrypoints from the dominant language.
    # In a repo that's 95% C and 5% Python, a C main() should rank above
    # a Python script even when the script has higher connectivity.
    # Weight = symbol_count / max_language_count, so the dominant language
    # always gets 1.0 and minority languages get proportionally less.
    lang_symbol_counts: dict[str, int] = defaultdict(int)
    for node in nodes:
        if node.language:
            lang_symbol_counts[node.language] += 1
    max_lang_count = max(lang_symbol_counts.values()) if lang_symbol_counts else 1

    def _language_weight(symbol_id: str) -> float:
        """Language dominance weight: 1.0 for dominant, less for minority."""
        sym = symbol_lookup.get(symbol_id)
        if not sym or not sym.host_language:
            return 0.0
        return lang_symbol_counts.get(sym.host_language, 0) / max_lang_count

    # One-hop transitive reach: an entrypoint's effective out-degree
    # includes the out-degree of its immediate callees (at 50% weight).
    # This handles the "thin wrapper" pattern: main() → tryMain() (many edges)
    # gets credit for tryMain's connectivity, outranking utility mains that
    # call many small functions directly.
    outgoing_counts: dict[str, int] = defaultdict(int)
    incoming_counts: dict[str, int] = defaultdict(int)
    direct_callees: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        outgoing_counts[edge.src] += 1
        incoming_counts[edge.dst] += 1
        direct_callees[edge.src].append(edge.dst)

    def _effective_out_degree(symbol_id: str) -> float:
        """Compute effective out-degree with one-hop transitive credit."""
        direct = outgoing_counts.get(symbol_id, 0)
        # Add callees' out-degree at 50% weight (one hop only, no recursion)
        transitive = sum(
            outgoing_counts.get(callee, 0) for callee in direct_callees[symbol_id]
        )
        return direct + 0.5 * transitive

    def _rank_order(eps: list[Entrypoint]) -> None:
        """Sort ``eps`` in place, best first, by the one entry order.

        ``rank_score`` first (ADR-0039 ruling 3: the base confidence plus
        the penalties, demotions and boosts). The score clamps at 1.0, so
        connected entries tie there, and the order among EQUAL scores is
        the tie-break (outside the fixed formula; ADR-0039 ruling 3 as
        amended):

        1. The entry's kind (:func:`entry_kind_tie_rank`): a
           manifest-declared script, then a program start (a ``main``, a
           ``__main__`` guard), then routes and the rest.
        2. Detection confidence: within one kind rank, the more surely
           detected first (a 0.95 route before a 0.90 handler).
        3. Language dominance: in a C-heavy repo, C main() ranks above a
           Python script even if the script has higher connectivity.
        4. Effective out-degree: the higher transitive reach first.
        5. A total order on the symbol (path, start line, name, symbol id),
           so the order depends neither on detection order nor on the hash
           seed.

        Two stable sorts: the total order ascending first, then the ranking
        keys descending, which keeps the first order among their ties.
        """
        eps.sort(key=lambda ep: _symbol_total_order(
            symbol_lookup.get(ep.symbol_id), ep.symbol_id))
        eps.sort(
            key=lambda ep: (
                ep.rank_score,
                -entry_kind_tie_rank(ep),
                _detection_confidence(ep),
                _language_weight(ep.symbol_id),
                _effective_out_degree(ep.symbol_id),
            ),
            reverse=True,
        )

    # Apply penalties for test files and vendor code (ADR-0039 ruling 3: these
    # are RANKING adjustments — they deprioritize an entrypoint without making
    # it less certainly an entrypoint — so they mutate ``rank_score``, leaving
    # detection ``confidence`` at the construction base).
    # Entrypoints whose rank_score was deliberately demoted and which must NOT
    # be re-inflated by the ADDITIVE connectivity boost below. Three categories
    # populate it (infrastructure-path exports, build wrappers, vendored
    # exports); they share one skip-set so a new demoted category only has to
    # add to it. Without it a x0.1 demotion to 0.0225 is undone by an
    # in-degree boost of up to +0.35 and the entry climbs back over the
    # MIN_ENTRYPOINT_CONFIDENCE floor — the demotion looks applied but the
    # entry still seeds `--entry auto`.
    boost_suppressed_ids: set[str] = set()
    for ep in unique_entrypoints:
        sym = symbol_lookup.get(ep.symbol_id)
        if sym is None:
            continue  # pragma: no cover - symbol should always exist

        # Where the code lives: test x 0.1, utility / example / docs x 0.5,
        # vendored or derived x 0.3 (``path_rank_penalties``, which says why
        # each predicate is the one it is). Applied one factor at a time, in
        # that order.
        for factor in path_rank_penalties(sym):
            ep.rank_score *= factor

        # WI-batit: demote Maven/Gradle build-wrapper scripts (mvnw/gradlew).
        # A checked-in wrapper is a tier-1 repo-root shell script, so none of
        # the penalties above fire and its large out-degree would otherwise
        # boost it above the real API surface, making it the default
        # --entry auto seed. It is build tooling, never the code a developer
        # wants to slice from. Tracked so the connectivity boost skips it too,
        # otherwise the boost re-inflates it.
        if (
            ep.kind == EntrypointKind.SHELL_SCRIPT
            and sym.path
            and sym.path.rsplit("/", 1)[-1] in _BUILD_WRAPPER_BASENAMES
        ):
            ep.rank_score *= 0.1
            boost_suppressed_ids.add(ep.symbol_id)

        # Penalty for Go main()s in deeply nested cmd/ directories (50%).
        # In Go repos, top-level cmd/<name>/ holds the primary application
        # binaries.  Deeply nested cmd/ (e.g., builtin/logical/consul/cmd/)
        # holds plugin shims and tool binaries that should not outrank the
        # actual server entrypoint.  Depth threshold: cmd/ preceded by 2+
        # path components is considered "deeply nested".
        if (
            ep.kind == EntrypointKind.MAIN_FUNCTION
            and sym.language == "go"
            and sym.path
        ):
            parts = sym.path.split("/")
            for i, part in enumerate(parts):
                if part == "cmd" and i >= 2:
                    ep.rank_score *= 0.5
                    break

    # Application demotion: when real semantic entrypoints exist (routes,
    # commands, main, controllers), library_export entries are just API
    # visibility markers, not developer-facing entrypoints.  Heavily demote
    # them so routes/commands dominate the entrypoint list. Otherwise a Go
    # app's thousands of uppercase-symbol exports drown out its HTTP routes.
    # The demotion is language-agnostic — any app with routes+exports
    # benefits.
    #
    # Only entries whose role says the language HOSTS AN APPLICATION
    # (:data:`APPLICATION_KINDS`) trigger demotion. Tests, library exports,
    # framework-reflected classes and shape fallbacks do not count (a library
    # with tests but no routes keeps its exports at full confidence).
    # Per-language demotion: only demote library_export entries when their
    # own language has semantic entrypoints, so a few Python helper scripts
    # (with main()) do not suppress a Lean library's exports. Lean exports
    # ARE the right entrypoints for a Lean library — Python main() is
    # incidental tooling.
    #
    # That carve-out protects FIRST-PARTY API surface, so it does not extend
    # to VENDORED code (WI-batit). A tier>=3 export is third-party code the
    # repo merely carries; it is never the API surface a developer slices
    # from, in any language. Without this, bundled JS in a repo with no JS
    # semantic entrypoints would keep 0.75 * 0.3 = 0.225, above the 0.10
    # floor, and seed both `slice --entry auto` and the reverse slice (which
    # ranks with the same detect_entrypoints call) ahead of the real
    # application handlers.
    # Scoped by TIER, not by a vendor-path allowlist, so it is the supply-chain
    # axis doing the work rather than a second hand-curated basename set.
    langs_with_semantic: set[str] = set()
    for ep in unique_entrypoints:
        if ep.kind in APPLICATION_KINDS:
            sym = symbol_lookup.get(ep.symbol_id)
            # host_language: a route entrypoint sits ON its marker for go and
            # rails, and a marker is a Class-B stand-in with language None
            # (WI-mupal); it still says the repo serves routes in that language.
            if sym and sym.host_language:
                # Only PRODUCTION code says the language hosts an
                # application: an entry in a test, example / utility or
                # vendored file (any the ranking penalizes,
                # ``path_rank_penalties``) does not. Otherwise example
                # routes in a library's examples/, the mains of its test
                # tree or a vendored main would demote its core exports.
                # No count threshold: an application with one production
                # main beside hundreds of exports is an application.
                if path_rank_penalties(sym):
                    continue
                langs_with_semantic.add(sym.host_language)
    declares_api = _ExportsMapPackages(repo_root)
    for ep in unique_entrypoints:
        if ep.kind == EntrypointKind.LIBRARY_EXPORT:
            sym = symbol_lookup.get(ep.symbol_id)
            lang = sym.language if sym else None
            # Tier >= 3 is vendored (3) OR derived (4) code: the ordinal
            # reading of the tier is the documented contract (module docstring,
            # ADR-0041), and a generated export is no more the repo's API than
            # a vendored one. Named for both so the predicate says what it
            # holds (WI-daruz).
            is_vendored_or_derived = sym is not None and sym.supply_chain_tier >= 3
            # A JS/TS package whose package.json declares ``exports`` has said
            # what its API is, so its exports stay listed beside its server
            # (vite: the dev server and the exported API are one package).
            # Production entries elsewhere still demote every other export.
            if is_vendored_or_derived or (
                lang and lang in langs_with_semantic
                and not (sym is not None and declares_api(sym))
            ):
                ep.rank_score *= 0.1  # 90% ranking reduction, same as test penalty
                # A vendored or derived export is not the repo's own API in any
                # repo, so the demotion must stick — suppress the boost
                # unconditionally.
                # Infrastructure-path exports (telemetry/, metrics/, logging/)
                # are internal plumbing, not developer-facing API, and get the
                # same treatment; the boost alone would otherwise lift them
                # back over the floor.
                if is_vendored_or_derived or (
                    sym and sym.path and is_infrastructure_path(sym.path)
                ):
                    boost_suppressed_ids.add(ep.symbol_id)

    # Boost rank_score (not confidence) based on connectivity: the
    # effective out-degree above (one-hop transitive reach).
    #
    # The boost is scaled by language dominance: entrypoints from the
    # dominant language get the full boost, while minority languages get
    # a reduced boost (minimum 50%). This prevents a Python script with
    # many outgoing edges from outranking a C main() in a 95% C codebase.
    # (The connectivity fallback's picks are not here yet: they are chosen
    # by out-degree and added after this loop, so they are never boosted.)
    for ep in unique_entrypoints:
        # Skip connectivity boost for TEST_FUNCTION entrypoints and any
        # entrypoint in a test file.  Without this, a test function with
        # 0.80 * 0.1 (test penalty) = 0.08 gets boosted to 0.33 by
        # connectivity, passing the MIN_ENTRYPOINT_CONFIDENCE filter and
        # flooding the entrypoint list with test functions.
        if ep.kind == EntrypointKind.TEST_FUNCTION:
            continue
        sym = symbol_lookup.get(ep.symbol_id)
        if sym and sym.path and is_test_node(sym.path, sym.meta):
            continue
        # Skip the connectivity boost for deliberately-demoted entries
        # (infrastructure-path exports, build wrappers, vendored exports).
        # Like test functions, these are already demoted and the ADDITIVE boost
        # would bring them back above the ranking floor. See
        # ``boost_suppressed_ids`` for why all three share one set.
        if ep.symbol_id in boost_suppressed_ids:
            continue
        effective_edges = _effective_out_degree(ep.symbol_id)
        in_degree = incoming_counts.get(ep.symbol_id, 0)

        # For library_export entrypoints, in-degree (how many callers
        # depend on this) is more relevant than out-degree. A class like
        # ByteBuf (called from hundreds of sites) should rank above a
        # microbenchmark main (in-degree 0) even though both have high
        # out-degree. Cap at 0.35
        # (higher than the 0.25 out-degree cap) because in-degree directly
        # measures architectural importance.
        if ep.kind == EntrypointKind.LIBRARY_EXPORT and in_degree > 0:
            # WI-dojor + ADR-0039 ruling 3: the additive in-degree connectivity
            # boost (cap +0.35) is a ranking-prominence signal -> rank_score.
            in_boost = min(0.35, math.log(1 + in_degree) / 8)
            lang_scale = 0.5 + 0.5 * _language_weight(ep.symbol_id)
            ep.rank_score = min(1.0, ep.rank_score + in_boost * lang_scale)

        if effective_edges > 0:
            # Logarithmic boost: diminishing returns for very high counts
            # log(1 + 10) / 10 ≈ 0.24, log(1 + 100) / 10 ≈ 0.46
            # Cap at 0.25 to avoid overwhelming the base confidence
            raw_boost = min(0.25, math.log(1 + effective_edges) / 10)
            # Scale by language dominance: dominant language (1.0) gets
            # full boost, minority language (0.05) gets ~53% of boost.
            # Formula: 0.5 + 0.5 * weight → range [0.5, 1.0]
            lang_scale = 0.5 + 0.5 * _language_weight(ep.symbol_id)
            connectivity_boost = raw_boost * lang_scale
            ep.rank_score = min(1.0, ep.rank_score + connectivity_boost)

    # Connectivity-based fallback: when no detected entry would stay above
    # the rank floor, select the most-connected callable symbols as
    # pseudo-entrypoints, so that --entry auto has something to start from
    # in a repo no YAML pattern speaks for. Asked of the final scores, not of whether anything was
    # detected: a library whose only detected entries are its tests has
    # candidates (0.80 x 0.1 = 0.08 each) and, after the floor, no entry.
    # The picks take the path penalties like any entry and no connectivity
    # boost (out-degree is how they were chosen).
    if not any(ep.rank_score >= MIN_ENTRYPOINT_CONFIDENCE for ep in unique_entrypoints):
        fallback = _connectivity_fallback(nodes, edges)
        for ep in fallback:
            for factor in path_rank_penalties(symbol_lookup[ep.symbol_id]):
                ep.rank_score *= factor
        unique_entrypoints.extend(fallback)

    # Route-label deduplication: multiple symbols (route symbol, handler
    # method, different registration sites) can produce HTTP_ROUTE entrypoints
    # with the same (method, path). Group by label and keep, per unique
    # label, the entry the entry order puts first. It runs after the
    # ranking adjustments: a route's own score does not depend on the other
    # entries, and the library-export demotion above counts every detected
    # route, so which duplicate is kept changes no other entry's score.
    route_label_groups: dict[str, list[Entrypoint]] = defaultdict(list)
    non_route_eps: list[Entrypoint] = []
    for ep in unique_entrypoints:
        if ep.kind == EntrypointKind.HTTP_ROUTE and ep.label.startswith("HTTP "):
            route_label_groups[ep.label].append(ep)
        elif ep.kind == EntrypointKind.WEBSOCKET_HANDLER and ep.label.startswith("WS "):
            # Path-bearing WS routes ("WS /ws") dedup like HTTP routes so the
            # handler concept and the minted route symbol collapse to one;
            # pathless WS handlers ("<Framework> WebSocket handler") fall
            # through and stay distinct (WI-kuvig/WI-lomoz).
            route_label_groups[ep.label].append(ep)
        else:
            non_route_eps.append(ep)
    for _label, eps in route_label_groups.items():
        # ADR-0039 ruling 3: dedup keeps the most PROMINENT entrypoint per
        # route label, a ranking decision, so it is the entry order's first,
        # read on the final rank_score. Ordered by rank_score alone,
        # duplicates of equal score would keep whichever was detected first;
        # read before the penalties, a test-file duplicate could be kept and
        # then fall under the floor, taking the route out of the list.
        _rank_order(eps)
        non_route_eps.append(eps[0])
    unique_entrypoints = non_route_eps

    # Sort best first for better --entry auto behavior: rank_score, then the
    # tie-break among equal scores (``_rank_order``).
    _rank_order(unique_entrypoints)

    return unique_entrypoints


def _detection_confidence(ep: Entrypoint) -> float:
    """``ep.confidence`` as a sort key, refusing an entry that has none.

    Every detector sets a literal confidence, so a missing one (``None``,
    NaN, or anything that is not a number) is a defect upstream. Ordering it
    as 0 or as 1 would put it silently last or first among its ties, so it
    raises instead, naming the entry.
    """
    # Read as ``object``: the field is typed float, and this guards the
    # value an untyped caller may have left in it.
    conf: object = ep.confidence
    if not isinstance(conf, (int, float)) or math.isnan(conf):
        raise ValueError(
            f"entry point {ep.symbol_id!r} ({ep.label!r}) has no detection "
            f"confidence ({conf!r}); entry points of equal rank_score are "
            "ordered by it"
        )
    return float(conf)


def apply_rank_floor(candidates: List[Entrypoint]) -> List[Entrypoint]:
    """``candidates`` without those under the ``MIN_ENTRYPOINT_CONFIDENCE`` floor.

    A rank floor (ADR-0039 ruling 3: keyed on rank_score, not confidence).
    After all adjustments (test penalty, vendor penalty, library demotion),
    an entry this low is ranked as not really an entry -- e.g. a
    library_export demoted from 0.75 to 0.075 when semantic entries exist,
    or a test-code handler at x0.1. Order is kept. A reachability consumer
    (dead-code-maybe's seeds) reads this list, not the capped overview: the
    cap is for display, and an entry past it is no less an entry (WI-mitoj).
    """
    return [
        ep for ep in candidates
        if ep.rank_score >= MIN_ENTRYPOINT_CONFIDENCE
    ]


def apply_rank_floor_and_cap(
    candidates: List[Entrypoint],
    nodes: Sequence[Symbol],
) -> List[Entrypoint]:
    """The ranked overview: ``candidates`` floored, then capped.

    Takes :func:`detect_entrypoint_candidates`'s list (sorted best first) and
    the nodes of the same graph: their number (stand-ins excluded,
    :func:`entrypoint_cap_basis`) sizes the cap, and their paths
    are the source files the cap deals tied slots across
    (:func:`_diversity_cap`). Builds new lists and mutates nothing, so the
    caller can derive ``request_ingress`` from the same candidates afterwards.
    """
    kept = apply_rank_floor(candidates)

    # Cap the number of returned entrypoints.
    # The cap scales with repo size: small repos get 50, large repos up to 500.
    # This ensures large codebases with hundreds of controllers don't lose
    # most of their entrypoints to a fixed cap. The size is the code's, not
    # the stand-ins' (entrypoint_cap_basis, WI-mitoj).
    cap = compute_entrypoint_cap(entrypoint_cap_basis(nodes))
    if len(kept) > cap:
        kept_ids = {ep.symbol_id for ep in kept}
        files: dict[str, str] = {
            node.id: node.path for node in nodes
            if node.id in kept_ids and node.path
        }
        kept = _diversity_cap(kept, cap, files)

    return kept


def detect_entrypoints(
    nodes: List[Symbol],
    edges: List[Edge],
    repo_root: Optional[Path] = None,
) -> List[Entrypoint]:
    """Detect entrypoints: the ranked candidates, floored and capped.

    :func:`detect_entrypoint_candidates` detects and ranks;
    :func:`apply_rank_floor_and_cap` applies the ``MIN_ENTRYPOINT_CONFIDENCE``
    floor and the size cap. Every reader of a ranked overview calls this;
    the survey writer calls the halves so it can also write
    ``request_ingress`` (:func:`request_ingress_entries`).
    """
    return apply_rank_floor_and_cap(
        detect_entrypoint_candidates(nodes, edges, repo_root=repo_root), nodes,
    )


def request_ingress_entries(
    candidates: List[Entrypoint],
) -> List[dict[str, str]]:
    """The ``request_ingress`` list: every request handler, uncapped (WI-vumig).

    One ``{symbol_id, kind, label}`` per candidate whose kind is in
    :data:`REQUEST_INGRESS_KINDS`, in rank order, taken BEFORE the floor and
    the cap. ``entrypoints`` is a ranked overview and the floor and cap are
    right for it; verify-claims' unseeded-ingress disclosure is a
    completeness statement, and reading the overview would make it silently
    partial, since the per-kind 40% quota drops route handlers in large repos.
    A test-code handler is listed too (it ranks x0.1 and falls under the
    floor); the disclosure's own production scope decides whether to name it.
    """
    return [
        {"symbol_id": ep.symbol_id, "kind": ep.kind.value, "label": ep.label}
        for ep in candidates
        if ep.kind.value in REQUEST_INGRESS_KINDS
    ]


# Maximum fraction of the entrypoint cap that a single kind may occupy.
# With 0.4, at most 40% of entrypoints can be of one kind (e.g., max 200
# GraphQL resolvers out of 500 total). This ensures diverse entrypoint types.
_MAX_KIND_FRACTION: float = 0.4


def _diversity_cap(
    entrypoints: list[Entrypoint],
    cap: int,
    files: Optional[Mapping[str, str]] = None,
) -> list[Entrypoint]:
    """Apply per-kind diversity capping to entrypoints.

    Ensures no single EntrypointKind takes more than _MAX_KIND_FRACTION of the
    total cap. Entrypoints are assumed to be pre-sorted by score (best first).
    When a kind exceeds its quota, remaining entrypoints of that kind are
    deferred to fill any remaining slots after all kinds have had their share.

    The cap cuts in three places: a kind's quota, the cap itself on the
    entries within quota, and the fill from the deferred ones. Each cut is
    :func:`take_dealing_ties`: entries of a higher score than the cut are
    kept as they are, and when the cut falls inside a group of EQUAL
    rank_score, that group's slots are dealt round-robin across source files.
    At a quota cut the group is the kind's own tied entries, so a quota is
    never exceeded; at the fill, a file's tied entries already kept count
    as slots it has been dealt, so a file the quota left out comes first.

    Args:
        entrypoints: Sorted list of entrypoints (best first).
        cap: Maximum total entrypoints to return.
        files: ``symbol_id`` -> source file. An entry not in it (or all of
            them, when it is None) is a file of its own.

    Returns:
        Capped list with per-kind diversity guarantee: the entries within
        quota in their input order, then the fill in its input order.
    """
    max_per_kind = max(1, int(cap * _MAX_KIND_FRACTION))
    known = files or {}

    def file_of(ep: Entrypoint) -> str:
        # A NUL prefix cannot occur in a path, so an entry without a known
        # file never shares a group with a real one.
        return known.get(ep.symbol_id) or f"\0{ep.symbol_id}"

    by_kind: dict[EntrypointKind, list[int]] = defaultdict(list)
    for i, ep in enumerate(entrypoints):
        by_kind[ep.kind].append(i)
    within_quota: set[int] = set()
    for indexes in by_kind.values():
        kind_eps = [entrypoints[i] for i in indexes]
        chosen = take_dealing_ties(kind_eps, max_per_kind, file_of)
        within_quota.update(indexes[j] for j in chosen)

    eligible = [ep for i, ep in enumerate(entrypoints) if i in within_quota]
    if len(eligible) >= cap:
        return [eligible[j] for j in take_dealing_ties(eligible, cap, file_of)]

    # Fill remaining slots from overflow (kinds that exceeded their quota)
    overflow = [ep for i, ep in enumerate(entrypoints) if i not in within_quota]
    dealt: Counter[tuple[Optional[float], str]] = Counter(
        (ep.rank_score, file_of(ep)) for ep in eligible
    )
    fill = take_dealing_ties(overflow, cap - len(eligible), file_of, dealt)
    return eligible + [overflow[j] for j in fill]


def take_dealing_ties(
    entrypoints: Sequence[Entrypoint],
    n: int,
    file_of: Callable[[Entrypoint], str],
    dealt: Optional[Counter[tuple[Optional[float], str]]] = None,
    score_of: Optional[Callable[[Entrypoint], Optional[float]]] = None,
) -> list[int]:
    """Indexes of the ``n`` entries a cut keeps from a best-first list.

    Every entry of a higher score than the ``n``-th is kept. The entries of
    the ``n``-th entry's score compete for the slots left (all of them fit
    unless the cut falls inside that group, so without a tie across the cut
    this is the first ``n``): they are dealt one per source file in turn,
    files in the order of their best entry, then a second per file, and so
    on. ``dealt`` counts the slots each (score, file) already holds from an
    earlier cut; a file's k-th entry here is its ``dealt + k``-th slot.
    Returned in list order.

    The score is ``rank_score`` unless ``score_of`` reads another one: the
    sketch's Entry Points groups order by the rank a line takes (a route
    marker takes the better of its own and its handler's) and cut by it
    (``sketch._format_entrypoints``).
    """
    if n >= len(entrypoints):
        return list(range(len(entrypoints)))
    if n <= 0:
        return []
    score = score_of or (lambda ep: ep.rank_score)
    cut_score = score(entrypoints[n - 1])
    group = [i for i, ep in enumerate(entrypoints) if score(ep) == cut_score]
    above = list(range(group[0]))
    file_rank: dict[str, int] = {}
    seen: Counter[str] = Counter()
    turns: list[tuple[int, int, int]] = []
    prior = dealt or Counter()
    for i in group:
        f = file_of(entrypoints[i])
        file_rank.setdefault(f, len(file_rank))
        turns.append((prior[(cut_score, f)] + seen[f], file_rank[f], i))
        seen[f] += 1
    turns.sort()
    return above + sorted(i for _t, _f, i in turns[: n - len(above)])
