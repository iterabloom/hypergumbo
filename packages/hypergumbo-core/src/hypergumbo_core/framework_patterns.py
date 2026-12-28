# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework pattern matching for symbol enrichment (ADR-3aaa).

This module provides data-driven framework detection using YAML pattern files.
Instead of hardcoding framework-specific logic in analyzers, patterns are
externalized to YAML files that match against symbol metadata.

How It Works
------------
1. Each framework has a YAML file in src/hypergumbo_core/frameworks/ (e.g., fastapi.yaml)
2. Patterns match against symbol metadata (decorators, base_classes, annotations)
3. When a pattern matches, the symbol is enriched with a "concept" (route, model, etc.)
4. Linkers use concepts to understand symbol semantics without framework knowledge

Also provides:

- Twelve language-convention pattern files (``_CONVENTION_PATTERN_IDS``:
  main-functions, test-frameworks, library-exports, naming-conventions, ...)
  that ``enrich_symbols`` applies on every repo regardless of framework
  detection.
- A user-channel override: a file in the user's ``frameworks.d`` channel whose
  stem or ``id:`` matches a framework id (or its alias) replaces the shipped
  YAML whole rather than merging into it (ADR-0047 ruling 10,
  ``load_framework_patterns``). A file that declares ``provenance: community``
  never replaces a definition: its patterns are added after the definition's
  own (ADR-0061 ruling 2), or stand alone for a framework nothing else defines.
  Such a file cannot name a route in words of its own: a row of it that
  extracts more than ``path`` and ``method``, or states a literal other than
  an HTTP verb, is not applied (``community_extract_ok``).
- Route-marker hygiene at enrichment: on a symbol that already carries a
  route marker, a redundant path-less ``route`` concept is dropped and its
  framework lifted onto ``route_framework`` (``_dedup_route_marker_concepts``,
  INV-vokak), and on any route-family marker a ``library_export`` match is
  dropped (``_drop_library_export_on_route_marker``, INV-liraj).
- Route-path composition inside ``enrich_symbols``: an APIRouter
  ``router_prefix`` is prepended to the symbol's route paths, a pattern's
  ``prefix_from_parent`` combines a method's path with its parent class's
  concept path (``_combine_route_paths``), and JAX-RS subresource-locator paths
  are chained through the locator methods that return a resource class
  (``_apply_subresource_locator_paths``).
- ``usage_row_names_call``: whether any ``usage:`` row, shipped or the
  user's, its framework detected or not, names a call in a language. An
  analyzer records a call-site UsageContext for a call handing over a local
  callable only when some row could match it, so the rows are the only list
  of call names worth recording and a new row needs no analyzer change
  (INV-rolul).
- Pipeline passes run outside ``enrich_symbols``:
  ``resolve_deferred_symbol_refs`` (resolves UsageContext handler references
  against the full symbol table once every analyzer has run),
  ``strip_test_file_only_concepts`` (drops ``is_test_file: false`` concepts
  from symbols supply-chain classification marked as test code),
  ``materialize_route_symbols`` and ``expand_class_based_view_routes`` (see
  below).

Pattern Types
-------------
**Definition-based (v1.0.x+):** Match against symbol definition metadata.

- Decorator patterns: Match function/method decorators (e.g., @app.get)
- Base class patterns: Match class inheritance (e.g., BaseModel), or a
  method's parent class bases (parent_base_class + method_name)
- Annotation patterns: Match Java annotations (e.g., @RequestMapping)
- Parameter type patterns: Match function parameter types (e.g., Depends)
- Adopts patterns: Match the modules a type adopts without inheriting from
  them (``adopts``, against ``meta["adopted_modules"]`` /
  ``meta["included_modules"]``: Elixir ``use``, Ruby ``include`` /
  ``extend``), e.g. ``use Phoenix.LiveView``, ``include Sidekiq::Worker``
- Further fields: symbol_name, symbol_kind, language, framework_role,
  meta_match, modifiers/modifiers_exclude, symbol_path and qualified_name
  (plus an is_test_file policy flag)

**Usage-based (v1.1.x):** Match against UsageContext records for call-based
frameworks where routing is done via function calls rather than decorators.

- Usage patterns: Match UsageContext kind/name/position (e.g., Django path(),
  Flask add_url_rule(), Go gin.GET())
- Extraction expressions: Pull route paths and methods from UsageContext metadata

Relationship to Route Symbols
-----------------------------
Enrichment adds ``concept: route`` to *handler* symbols (e.g., a Django view
function gets tagged as a route handler). This is complementary to — not a
replacement for — route-marker symbols. Route symbols are first-class IR
entities representing the route itself, consumed by the ``route_handler``
linker to create ``dispatches_to`` edges. Language analyzers create route
markers directly for routing DSLs and constructor-style routing (Go, JS/TS,
Django urls.py, Starlette ``Route``, Flask-RESTful ``add_resource``, Rails,
Phoenix, Laravel, Swift, Play ``conf/routes``).
For handlers enriched with ``concept: route`` that have no marker (decorator
and annotation frameworks such as JAX-RS, Spring, ASP.NET, FastAPI),
``materialize_route_symbols`` creates the marker.
``expand_class_based_view_routes`` splits a Django CBV ``ANY`` route into one
route per declared HTTP method. Handler enrichment comes from definition
metadata or from UsageContext records, depending on the pattern.

Why This Design
---------------
- Separation of concerns: Analyzers extract metadata, patterns add semantics
- Extensibility: New frameworks added by creating YAML files, no code changes
- Maintainability: Framework-specific logic is centralized and declarative
- Testing: Patterns can be validated independently of analyzer code

Usage
-----
    from hypergumbo_core.framework_patterns import enrich_symbols

    # Enrich symbols in place with matched framework concepts. Pass the set of
    # detected framework ids directly; enrich_symbols loads each framework's
    # YAML patterns internally (signature: enrich_symbols(symbols,
    # detected_frameworks, usage_contexts=None, report=None); ``report``
    # collects per-pattern-YAML gain counts, WI-tivif).
    enriched = enrich_symbols(symbols, detected_frameworks)
"""

from __future__ import annotations

import dataclasses
import functools
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hypergumbo_core.name_matcher import NameMatcher

if TYPE_CHECKING:
    from .ir import Edge, Symbol

# Import UsageContext at runtime since it's used by matches_usage and extract_usage_value
from . import kept_work
from .axis_meta_keys import filter_meta_key, write_meta_key
from .framework_evidence import (
    NAMED_CHAIN_LANGUAGES,
    ImportEvidence,
    language_family,
    unit_of,
)
from .ir import UsageContext
from .member_names import member_short_name
from .taxonomy import get_language
from .reference_candidates import (
    CandidatePool,
    NameTiers,
    two_tier_name_table,
)
from .type_visibility import without_type_arguments
from .yaml_catalogs import (
    LOAD_FAILURES,
    CatalogueError,
    read_catalogue_yaml,
    reject_unknown_keys,
    unquoted_if_community,
)

# Note for YAML authors: if your framework's canonical usage is manifest-declared
# but never imported in app code (Rails-style autoload-by-convention), also add
# its framework ID to `profile._AUTOLOAD_BY_CONVENTION_FRAMEWORKS`. See the
# docstring at `profile.py` near `_AUTOLOAD_BY_CONVENTION_FRAMEWORKS` for
# inclusion criteria and counter-examples (Sinatra, Django, FastAPI all fall
# through the standard import-edge check and do NOT belong in that set).


@dataclass
class UsagePatternSpec:
    """Specification for matching usage contexts.

    Usage patterns match against UsageContext records emitted by analyzers
    for call-based frameworks like Django, Express, Go Gin.

    Attributes:
        kind: Regex pattern to match context kind (call, export, library_export, macro)
        name: Regex pattern to match context_name (function called, var defined, etc.)
        position: Regex pattern to match position (args[1], :get, default, etc.)
    """

    kind: str | None = None
    name: str | None = None
    position: str | None = None

    # Compiled regex patterns
    _kind_re: re.Pattern[str] | None = field(default=None, repr=False, compare=False)
    _name_re: re.Pattern[str] | None = field(default=None, repr=False, compare=False)
    _position_re: re.Pattern[str] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Compile regex patterns for efficiency."""
        self._kind_re = re.compile(self.kind) if self.kind else None
        self._name_re = re.compile(self.name) if self.name else None
        self._position_re = re.compile(self.position) if self.position else None

    def matches(self, ctx: "UsageContext") -> bool:
        """Check if this spec matches the given usage context.

        All specified patterns must match for a match to succeed.
        Unspecified patterns (None) match anything.

        Args:
            ctx: The UsageContext to check

        Returns:
            True if all specified patterns match, False otherwise.
        """
        if self._kind_re and not self._kind_re.search(ctx.kind):
            return False
        if self._name_re and not self._name_re.search(ctx.context_name):
            return False
        if self._position_re and not self._position_re.search(ctx.position):
            return False
        return True


#: The meta keys ``adopts:`` reads, in order.
_ADOPTED_META_KEYS = ("adopted_modules", "included_modules")


def _adopted_names(symbol: "Symbol") -> list[str]:
    """The modules ``symbol`` adopts (:data:`_ADOPTED_META_KEYS`), as its
    analyzer wrote them. A value that is not a list of names gives nothing."""
    meta = symbol.meta or {}
    values = [meta.get(key) for key in _ADOPTED_META_KEYS]
    return [
        name
        for value in values if isinstance(value, list)
        for name in value if isinstance(name, str)
    ]


@dataclass
class Pattern:
    """A single pattern to match against symbol metadata or usage contexts.

    Patterns are OR'd within a concept - if any pattern matches, the concept
    is assigned to the symbol.

    Definition-based patterns (v1.0.x):
    - decorator, base_class, annotation, parameter_type, symbol_kind

    Definition-based patterns (v1.1.x):
    - parent_base_class: Match methods whose parent class extends a specific base
    - method_name: Match a member by its OWN name, without its owner

    Language convention patterns (v1.2.x):
    - symbol_name: Match the whole ``Symbol.name`` (for main() detection, etc.)
    - language: Filter by symbol's language (AND'd with other conditions)
    symbol_name + parameter_type are AND'd together (WI-jonin), and so are
    method_name + parent_base_class.

    Conditions on the symbol itself, which hold whichever field a row
    matches by: symbol_kind, framework_role, meta_match (and the filters
    language, symbol_path, qualified_name, modifiers).

    ``symbol_name`` or ``method_name``? Analyzers name a member with its
    owner (``MathTest.test_adds``, Ruby ``MathTest#test_adds``, Rust
    ``Suite::run``; a Python function nested in another is
    ``outer.inner``). ``symbol_name`` is searched in that whole name, so
    ``^test_`` there means "the OUTERMOST name starts with test_": it
    misses every method and hits every helper nested in a test function.
    ``method_name`` is matched from the start of the member's own name
    (``member_names.split_member_name``), and an unqualified name is its
    own. A row about what a member is called wants ``method_name``.

    Usage-based patterns (v1.1.x):
    - usage: UsagePatternSpec to match against UsageContext records
    - extract: Dict of extraction expressions for extracting values from metadata

    Path inheritance (v1.3.x):
    - prefix_from_parent: Inherit path prefix from parent class's concept
      Example: NestJS @Get(':id') on method inherits prefix from @Controller('/users')
      on class, resulting in combined path '/users/:id'. The value is the concept
      name to look up on the parent class (e.g., "controller").

    Attributes:
        concept: The concept type this pattern identifies (route, model, task, etc.)
        decorator: Regex pattern to match against decorator names
        base_class: Regex pattern to match against base class names
        adopts: Regex pattern (``match``, on the full name) against the
            modules the type adopts without inheriting from them:
            ``meta["adopted_modules"]`` (Elixir: the modules a ``use`` runs
            and the behaviours they declare) and ``meta["included_modules"]``
            (Ruby ``include`` / ``extend``). ``use Phoenix.LiveView`` and
            ``include Sidekiq::Worker`` are how those frameworks are told
            which module is theirs; ``base_class`` cannot say it, because
            nothing is inherited and the inheritance linkers read
            ``base_classes``.
        parent_base_class: Regex pattern to match parent class's base classes (for methods)
        method_name: Regex pattern matched (``re.match``) against the member's own
            name: ``Symbol.name`` after its last owner separator (``.``, ``#``, ``::``)
        symbol_name: Regex pattern searched (``re.search``) in the whole ``Symbol.name``
        language: Regex pattern to filter by symbol's language
        annotation: Regex pattern to match against Java annotations
        parameter_type: Regex pattern to match against parameter types, read
            from ``Symbol.meta["parameters"]`` (ADR-0058: never the signature)
        symbol_kind: Regex pattern to match against symbol kind field. Declared
            beside any other field it is a condition, not an alternative
        framework_role: Regex pattern to match against ``Symbol.meta["framework_role"]``
            (ADR-0027 Phase 3 fold residue — see audit-findings 0013). Use this
            field for framework-participation patterns (route, event_publisher,
            websocket_endpoint, …) instead of overloading ``symbol_kind``.
        meta_match: Dict of ``Symbol.meta`` key → regex pattern. Each key must
            be present in ``Symbol.meta`` and its string-coerced value must
            match the regex. It binds rules to ADR-0027 fold-residue meta values
            rather than to ``symbol_kind`` (devDependency → kind="dependency" +
            meta["dependency_scope"]="dev", tsconfig → kind="file" +
            meta["config_format"]="tsconfig", etc.) (WI-limas).
            framework_role has its own dedicated field because it has bespoke
            per-pattern-type interaction with symbol_name; meta_match handles
            every other ADR-0027 fold-residue axis uniformly.
        modifiers: Regex pattern requiring at least one modifier to match (positive filter)
        modifiers_exclude: Regex pattern to reject symbols with matching modifiers
        symbol_path: Regex pattern to match against symbol's file path (search, not match)
        qualified_name: Regex pattern to match against ``Symbol.qualified_name``
            (search, not match). A filter, like ``language`` and ``symbol_path``:
            it must hold for the row to match by any of its other fields, and
            a symbol with no qualified name never passes it. It is how a row
            asks for what the language scopes a name by where the analyzer
            records that in the qualified name: Go's package (``main.main``),
            Haskell's module (``Main.main``).
        extract_path: JSONPath-like expression to extract route path from metadata
        extract_method: How to derive HTTP method (decorator_suffix, kwargs.methods, etc.)
        prefix_from_parent: Concept name to look up on parent class for path prefix
        usage: UsagePatternSpec for matching against UsageContext (v1.1.x)
        extract: Dict of extraction expressions for usage-based patterns (v1.1.x)
    """

    concept: str
    decorator: str | None = None
    base_class: str | None = None
    adopts: str | None = None
    parent_base_class: str | None = None
    method_name: str | None = None
    symbol_name: str | None = None
    language: str | None = None
    annotation: str | None = None
    parameter_type: str | None = None
    symbol_kind: str | None = None
    framework_role: str | None = None
    meta_match: dict[str, str] | None = None
    extract_path: str | None = None
    extract_method: str | None = None
    prefix_from_parent: str | None = None
    modifiers: str | None = None
    modifiers_exclude: str | None = None
    symbol_path: str | None = None
    qualified_name: str | None = None
    # WI-bosab: when set to False, the concept this pattern produces is stripped
    # from symbols the supply-chain classifier marks as test code (see
    # ``strip_test_file_only_concepts``). A plain tri-state bool (not a regex),
    # so no ``__post_init__`` compilation. None = no test-file policy.
    is_test_file: bool | None = None
    usage: UsagePatternSpec | None = None
    extract: dict[str, str] | None = None

    def __post_init__(self) -> None:
        """Compile regex patterns for efficiency."""
        # WI-pisab: symbol-meta matchers for inheritance / type-annotation
        # semantics (base_class, parent_base_class, annotation,
        # parameter_type) use NameMatcher so that anchored YAML patterns
        # (e.g., ``^BaseModel$``) still match a source spelling qualified
        # by a different import style (e.g., ``pydantic.BaseModel`` via
        # ``import pydantic``). NameMatcher falls back to the terminal
        # dotted segment when the raw-source regex misses.
        #
        # decorator stays on raw re.compile. The decorator YAML corpus uses
        # dispatch-set triplets — e.g., celery.yaml pairs ``^task$`` for
        # ``@task`` with ``^(celery|app)\.task$`` for ``@app.task``, and
        # jakarta-cdi.yaml pairs ``^ApplicationScoped$`` with
        # ``^jakarta\.enterprise\.context\.ApplicationScoped$``. Terminal
        # fallback would break the mutual exclusion (``^task$`` would
        # match ``@app.task`` via the terminal segment, firing two rules
        # against one decorator).
        #
        # Non-symbol-meta fields (method_name, symbol_name, language,
        # modifiers, symbol_path, qualified_name, symbol_kind) compare against structural
        # symbol attributes — not import-scoped spellings — so they stay
        # on raw re.compile.
        self._decorator_re = (
            re.compile(self.decorator) if self.decorator else None
        )
        self._base_class_re = (
            NameMatcher(self.base_class) if self.base_class else None
        )
        # ``adopts`` is a raw regex on the module's full name: a terminal
        # segment fallback would let ``^Worker$`` match ``Oban.Worker``, and
        # the analyzers write the adopted names in full.
        self._adopts_re = re.compile(self.adopts) if self.adopts else None
        self._parent_base_class_re = (
            NameMatcher(self.parent_base_class) if self.parent_base_class else None
        )
        self._method_name_re = (
            re.compile(self.method_name) if self.method_name else None
        )
        self._symbol_name_re = (
            re.compile(self.symbol_name) if self.symbol_name else None
        )
        self._language_re = re.compile(self.language) if self.language else None
        self._annotation_re = (
            NameMatcher(self.annotation) if self.annotation else None
        )
        self._param_type_re = (
            NameMatcher(self.parameter_type) if self.parameter_type else None
        )
        self._symbol_kind_re = (
            re.compile(self.symbol_kind) if self.symbol_kind else None
        )
        self._framework_role_re = (
            re.compile(self.framework_role) if self.framework_role else None
        )
        self._modifiers_re = (
            re.compile(self.modifiers) if self.modifiers else None
        )
        self._modifiers_exclude_re = (
            re.compile(self.modifiers_exclude) if self.modifiers_exclude else None
        )
        self._symbol_path_re = (
            re.compile(self.symbol_path) if self.symbol_path else None
        )
        self._qualified_name_re = (
            re.compile(self.qualified_name) if self.qualified_name else None
        )
        # WI-limas: compile per-key meta_match regexes. Values that don't
        # appear on Symbol.meta (or whose values fail to match) yield no
        # match, mirroring framework_role semantics.
        self._meta_match_re: dict[str, re.Pattern[str]] | None = (
            {key: re.compile(pat) for key, pat in self.meta_match.items()}
            if self.meta_match
            else None
        )

    def _meta_match_ok(self, symbol: Symbol) -> tuple[bool, dict[str, str]]:
        """Check whether ``self.meta_match`` constraints all match.

        Returns ``(ok, matched_pairs)``. When no meta_match is declared the
        result is ``(True, {})`` (vacuously satisfied).
        """
        if not self._meta_match_re:
            return True, {}
        meta = symbol.meta or {}
        matched: dict[str, str] = {}
        for key, regex in self._meta_match_re.items():
            if key not in meta:
                return False, {}
            value = meta[key]
            if value is None:
                return False, {}
            value_str = str(value)
            if not regex.match(value_str):
                return False, {}
            matched[key] = value_str
        return True, matched

    def _kind_and_role(self, symbol: Symbol) -> dict[str, str] | None:
        """The ``symbol_kind`` / ``framework_role`` conjunct of a match.

        ``symbol_kind`` matches ``Symbol.kind`` (canonical Cluster A
        construct); ``framework_role`` matches ``Symbol.meta["framework_role"]``
        (ADR-0027 Phase 3 fold residue per audit-findings 0013). Either can be
        declared alone; both must match when both are. Returns the
        ``matched_*`` keys to record (empty when neither is declared), or None
        when a declared one does not match.
        """
        matched: dict[str, str] = {}
        if self._symbol_kind_re:
            if self._symbol_kind_re.match(symbol.kind) is None:
                return None
            matched["matched_symbol_kind"] = symbol.kind
        if self._framework_role_re:
            framework_role = (symbol.meta or {}).get("framework_role")
            if framework_role is None or self._framework_role_re.match(framework_role) is None:
                return None
            matched["matched_framework_role"] = framework_role
        return matched

    def _also_required(self, symbol: Symbol) -> dict[str, Any] | None:
        """The row's conditions on the symbol itself, whatever it matches by.

        ``symbol_kind``, ``framework_role`` and ``meta_match`` say what the
        symbol IS, so they bind every match type: a row with ``method_name``
        and ``symbol_kind: ^method$`` does not match a function, and a row
        with ``base_class`` and ``symbol_kind: ^class$`` does not match an
        interface. (Two match types checked them and the others ignored
        them: a Lit ``render`` row declared for methods matched every
        function named ``render``.) Returns the ``matched_*`` keys to record
        on a result, empty when the row declares none of the three, or None
        when one of them does not hold.
        """
        kind_role = self._kind_and_role(symbol)
        if kind_role is None:
            return None
        meta_ok, matched_meta = self._meta_match_ok(symbol)
        if not meta_ok:
            return None
        matched: dict[str, Any] = dict(kind_role)
        if self._meta_match_re:
            matched["matched_meta"] = matched_meta
        return matched

    def _check_filters(self, symbol: Symbol) -> bool:
        """Check language, path, qualified-name and modifier filters.

        Returns True if the symbol passes all filters, False to reject.
        """
        if self._language_re:
            if not symbol.language or not self._language_re.match(symbol.language):
                return False
        if self._symbol_path_re:
            if not symbol.path or not self._symbol_path_re.search(symbol.path):
                return False
        if self._qualified_name_re:
            # ADR-0032: read typed Symbol.qualified_name field
            if not symbol.qualified_name or not self._qualified_name_re.search(
                symbol.qualified_name
            ):
                return False
        if self._modifiers_re:
            if not symbol.modifiers:
                return False
            if not any(self._modifiers_re.match(m) for m in symbol.modifiers):
                return False
        if self._modifiers_exclude_re and symbol.modifiers:
            for modifier in symbol.modifiers:
                if self._modifiers_exclude_re.match(modifier):
                    return False
        return True

    def matches(self, symbol: Symbol) -> dict[str, Any] | None:
        """Check if this pattern matches the given symbol (first match only).

        Args:
            symbol: The symbol to check against this pattern

        Returns:
            Dict with extracted data if matched, None otherwise.
            The dict always includes 'concept' and may include 'path', 'method', etc.
        """
        all_matches = self.matches_all(symbol)
        return all_matches[0] if all_matches else None

    def matches_all(self, symbol: Symbol) -> list[dict[str, Any]]:
        """Check this pattern against the symbol, returning all matches.

        When a symbol has multiple decorators or annotations that match the
        same pattern, each produces a separate result. For example, a function
        with both @app.get('/path') and @app.options('/path') produces two
        route concepts with different HTTP methods.

        Args:
            symbol: The symbol to check against this pattern

        Returns:
            List of match result dicts. Empty if no matches.
        """
        if not self._check_filters(symbol):
            return []
        # symbol_kind, framework_role and meta_match are conditions on the
        # symbol itself: they hold, or the row matches by none of its other
        # fields (:meth:`_also_required`). What they matched is recorded on
        # every result.
        also_matched = self._also_required(symbol)
        if also_matched is None:
            return []

        # Get symbol metadata for matching
        decorators = symbol.meta.get("decorators", []) if symbol.meta else []
        base_classes = symbol.meta.get("base_classes", []) if symbol.meta else []
        annotations = symbol.meta.get("annotations", []) if symbol.meta else []
        parameters = symbol.meta.get("parameters", []) if symbol.meta else []

        results: list[dict[str, Any]] = []

        # Try decorator match — collect ALL matching decorators
        if self._decorator_re:
            for dec in decorators:
                dec_name = dec.get("name", "") if isinstance(dec, dict) else str(dec)
                match = self._decorator_re.match(dec_name)
                if match:
                    result: dict[str, Any] = {"concept": self.concept}
                    result["matched_decorator"] = dec_name
                    result.update(also_matched)
                    if self.extract_path and isinstance(dec, dict):
                        path = self._extract_value(dec, self.extract_path)
                        result["path"] = path if path else ""
                    if self.extract_method:
                        method = self._extract_http_method(dec, match, dec_name)
                        if method:
                            result["method"] = method
                    results.append(result)
            if results:
                return results

        # Try base class match
        if self._base_class_re:
            for base in base_classes:
                if self._base_class_re.matches(base):
                    return [{
                        "concept": self.concept, "matched_base_class": base,
                        **also_matched,
                    }]

        # Try adopted-module match: what the type takes its behaviour from
        # without inheriting (Elixir ``use``, Ruby ``include`` / ``extend``).
        if self._adopts_re:
            for adopted in _adopted_names(symbol):
                if self._adopts_re.match(adopted):
                    return [{
                        "concept": self.concept, "matched_adopts": adopted,
                        **also_matched,
                    }]

        # Try annotation match (Java) — collect ALL matching annotations
        if self._annotation_re:
            for ann in annotations:
                ann_name = ann.get("name", "") if isinstance(ann, dict) else str(ann)
                match = self._annotation_re.match(ann_name)
                if match:
                    result = {
                        "concept": self.concept, "matched_annotation": ann_name,
                        **also_matched,
                    }
                    if self.extract_path and isinstance(ann, dict):
                        path = self._extract_value(ann, self.extract_path)
                        result["path"] = path if path else ""
                    if self.extract_method:
                        method = self._extract_http_method_from_annotation(ann, match, ann_name)
                        if method:
                            result["method"] = method
                    results.append(result)
            if results:
                return results

        # Single-result match types below: parameter_type, symbol_name,
        # kind / role / meta alone, parent_base_class, method_name. These
        # produce at most one match per symbol, so wrap in a list.
        result = {"concept": self.concept}

        # Try parameter type match. Declared beside symbol_name it is an AND
        # (WI-jonin: a method NAMED ``ServeHTTP`` that TAKES a ``*Request``),
        # and decisive: neither half may then match alone below.
        if self._param_type_re:
            matched_type = next((
                param_type for param in parameters
                if (param_type := (
                    param.get("type") or "" if isinstance(param, dict) else str(param)
                )) and self._param_type_re.match(param_type)
            ), None)
            if self._symbol_name_re:
                if matched_type is None or not self._symbol_name_re.search(symbol.name):
                    return []
                result["matched_symbol_name"] = symbol.name
            if matched_type is not None:
                result.update(also_matched)
                result["matched_parameter_type"] = matched_type
                return [result]

        # Try symbol_name (for language conventions like main()).
        # Note: We use search() instead of match() to support end-of-string patterns
        # like "\.mount$" for Elixir qualified names (e.g., "MyApp.Pages.Index.mount")
        if self._symbol_name_re and self._symbol_name_re.search(symbol.name):
            result["matched_symbol_name"] = symbol.name
            result.update(also_matched)
            return [result]

        # A row that declares none of the fields above and below matches by
        # its kind / role / meta conditions alone, which held (WI-limas:
        # "every symbol whose meta key X matches /regex/" needs no kind).
        # A row that declares one of them and did not match by it does not
        # fall back to this.
        if also_matched and not (
            self._symbol_name_re
            or self._parent_base_class_re
            or self._method_name_re
            or self._decorator_re
            or self._base_class_re
            or self._adopts_re
            or self._annotation_re
            or self._param_type_re
        ):
            result.update(also_matched)
            return [result]

        # Try parent_base_class + method_name combined match (for lifecycle hooks)
        # Both conditions must match when both are specified
        if self._parent_base_class_re or self._method_name_re:
            parent_base_classes = (
                symbol.meta.get("parent_base_classes", []) if symbol.meta else []
            )

            # Check parent_base_class if specified
            parent_match = False
            matched_parent_base = None
            if self._parent_base_class_re:
                for base in parent_base_classes:
                    if self._parent_base_class_re.matches(base):
                        parent_match = True
                        matched_parent_base = base
                        break
            else:
                # No parent_base_class constraint, so it passes
                parent_match = True

            # Check method_name if specified
            method_match = False
            matched_method = None
            if self._method_name_re:
                # The member's OWN name, whatever joins it to its owner
                # ("MainActivity.onCreate", "MathTest#test_adds",
                # "Suite::run"); an unqualified name is its own.
                method_name = member_short_name(symbol.name)
                if self._method_name_re.match(method_name):
                    method_match = True
                    matched_method = method_name
            else:
                # No method_name constraint, so it passes
                method_match = True

            # Both must pass for a match
            if parent_match and method_match:
                if matched_parent_base:
                    result["matched_parent_base_class"] = matched_parent_base
                if matched_method:
                    result["matched_method_name"] = matched_method
                result.update(also_matched)
                return [result]

        return []

    def _extract_value(self, metadata: dict[str, Any], path: str) -> str | None:
        """Extract a value from metadata using a simple path expression.

        Supports:
        - "args[0]" - first positional argument
        - "kwargs.key" - keyword argument by name
        - "value" - direct attribute
        - Multiple paths separated by "|" (tries each until one succeeds)

        Args:
            metadata: Decorator/annotation metadata dict
            path: Path expression (e.g., "args[0]", "kwargs.value", "args[0]|kwargs.value")

        Returns:
            Extracted value as string, or None if not found.
        """
        # Support multiple paths separated by "|" (try each in order)
        if "|" in path:
            for single_path in path.split("|"):
                result = self._extract_single_value(metadata, single_path.strip())
                if result:
                    return result
            return None
        return self._extract_single_value(metadata, path)

    def _extract_single_value(self, metadata: dict[str, Any], path: str) -> str | None:
        """Extract a value from metadata using a single path expression.

        Unwraps single-element lists — Java array initializer syntax like
        ``@GetMapping({ "/vets" })`` produces ``args: [["/vets"]]``, so
        ``args[0]`` yields ``["/vets"]`` which must be unwrapped to ``"/vets"``.
        """
        if path.startswith("args["):
            # Extract array index
            try:
                idx = int(path[5:].rstrip("]"))
                args = metadata.get("args", [])
                if idx < len(args):
                    val = args[idx]
                    # Unwrap single-element lists (Java array initializers)
                    if isinstance(val, list) and len(val) == 1:
                        val = val[0]
                    return str(val)
            except (ValueError, IndexError):
                pass
        elif path.startswith("kwargs."):
            key = path[7:]
            kwargs = metadata.get("kwargs", {})
            if key in kwargs:
                val = kwargs[key]
                # Unwrap single-element lists (Java array initializers)
                if isinstance(val, list) and len(val) == 1:
                    val = val[0]
                return str(val)
        else:
            if path in metadata:
                return str(metadata[path])

        return None

    def _extract_http_method(
        self, metadata: dict[str, Any] | str, match: re.Match[str], dec_name: str
    ) -> str | None:
        """Extract HTTP method from decorator match.

        Args:
            metadata: Decorator metadata
            match: Regex match object from decorator name
            dec_name: The matched decorator name (e.g., "Get", "app.get")

        Returns:
            HTTP method string (GET, POST, etc.) or None.
        """
        if self.extract_method == "decorator_suffix":
            # Extract method from decorator name suffix (e.g., app.get -> GET)
            groups = match.groups()
            if groups:
                return groups[-1].upper()
        elif self.extract_method == "decorator_name_upper":
            # Use the decorator name directly as the method (e.g., Get -> GET)
            # This is useful for NestJS-style decorators where @Get() = GET method
            return dec_name.upper()
        elif self.extract_method and self.extract_method.startswith("kwargs."):
            # Extract from kwargs
            if isinstance(metadata, dict):
                key = self.extract_method[7:]
                kwargs = metadata.get("kwargs", {})
                methods = kwargs.get(key)
                if isinstance(methods, list) and methods:
                    method_str = str(methods[0])
                elif methods:
                    method_str = str(methods)
                else:
                    return None
                # Handle enum-style values like "RequestMethod.GET" -> "GET"
                if "." in method_str:
                    method_str = method_str.split(".")[-1]
                return method_str.upper()

        return None

    def _extract_http_method_from_annotation(
        self, metadata: dict[str, Any] | str, match: re.Match[str], ann_name: str
    ) -> str | None:
        """Extract HTTP method from annotation match.

        Args:
            metadata: Annotation metadata
            match: Regex match object from annotation name
            ann_name: The matched annotation name (e.g., "@GetMapping")

        Returns:
            HTTP method string (GET, POST, etc.) or None.
        """
        if self.extract_method == "annotation_prefix":
            # Extract method from the first regex capture group
            # e.g., @GetMapping -> "Get" capture group -> "GET"
            groups = match.groups()
            if groups:
                return groups[0].upper()
        elif self.extract_method == "annotation_name_upper":
            # Use the annotation name directly (strip @ prefix)
            if ann_name.startswith("@"):
                return ann_name[1:].upper()
            return ann_name.upper()

        return None

    def matches_usage(self, ctx: "UsageContext") -> dict[str, Any] | None:
        """Check if this pattern matches the given usage context (v1.1.x).

        Usage patterns enable YAML-driven route detection for call-based frameworks
        like Django URL patterns, Express routes, and Go Gin handlers.

        Args:
            ctx: The UsageContext to check against this pattern

        Returns:
            Dict with extracted data if matched, None otherwise.
            The dict always includes 'concept' and may include 'path', 'method', etc.
        """
        if not self.usage:
            return None

        if not self.usage.matches(ctx):
            return None

        result: dict[str, Any] = {"concept": self.concept}

        # Extract values using the extract DSL
        if self.extract:
            for key, expr in self.extract.items():
                value = extract_usage_value(ctx, expr)
                if value is not None:
                    result[key] = value

        return result


def extract_usage_value(ctx: "UsageContext", expr: str) -> str | None:
    """Extract a value from a UsageContext using an extraction expression.

    Supported expressions:
    - "literal:VALUE" - constant value (e.g., "literal:GET")
    - "metadata.PATH" - dot-notation path into metadata dict (e.g., "metadata.args[0]")
    - "context_name" - the context_name field
    - Transformations: "expr | uppercase", "expr | lowercase", "expr | split:DELIM | last"

    Args:
        ctx: The UsageContext to extract from
        expr: Extraction expression

    Returns:
        Extracted value as string, or None if not found/applicable.
    """
    # Handle pipe transformations
    if " | " in expr:
        parts = expr.split(" | ")
        value = extract_usage_value(ctx, parts[0].strip())
        if value is None:
            return None
        for transform in parts[1:]:
            transform = transform.strip()
            if transform == "uppercase":
                value = value.upper()
            elif transform == "lowercase":
                value = value.lower()
            elif transform.startswith("split:"):
                delim = transform[6:]
                parts_split = value.split(delim)
                value = delim.join(parts_split)  # Keep value for next transform
            elif transform == "last":
                # Assumes previous was split, take last element.
                # Re-parse to find delimiter from previous split.
                # (We're always inside the enclosing ``" | " in expr``
                # branch, so parts is guaranteed to exist.)
                for prev in reversed(parts[:parts.index(transform)]):
                    if prev.strip().startswith("split:"):
                        delim = prev.strip()[6:]
                        parts_split = value.split(delim)
                        value = parts_split[-1] if parts_split else value
                        break
        return value

    # Handle literal values
    if expr.startswith("literal:"):
        return expr[8:]

    # Handle context_name field
    if expr == "context_name":
        return ctx.context_name

    # Handle metadata paths
    if expr.startswith("metadata."):
        path = expr[9:]
        return _extract_from_metadata(ctx.metadata, path)

    # Handle position field
    if expr == "position":
        return ctx.position

    return None


def _extract_from_metadata(metadata: dict[str, Any], path: str) -> str | None:
    """Extract a value from metadata dict using a path expression.

    Supports:
    - "args[0]" - array index access
    - "kwargs.key" - nested dict access
    - "key" - direct key access

    Args:
        metadata: The metadata dict
        path: Path expression

    Returns:
        Extracted value as string, or None if not found.
    """
    if path.startswith("args["):
        try:
            idx = int(path[5:].split("]")[0])
            args = metadata.get("args", [])
            if idx < len(args):
                return str(args[idx])
        except (ValueError, IndexError):
            pass
    elif path.startswith("kwargs."):
        key = path[7:]
        kwargs = metadata.get("kwargs", {})
        if key in kwargs:
            return str(kwargs[key])
    else:
        if path in metadata:
            val = metadata[path]
            # List values (e.g., methods=["GET", "POST"]): join with comma
            if isinstance(val, list):
                return ",".join(str(v) for v in val)
            return str(val)

    return None


#: WI-hapon: the keys :meth:`FrameworkPatternDef.from_dict` reads. ``provenance``
#: and ``retrieved`` are read for the ADR-0061 tier and its disclosure.
_FILE_KEYS: frozenset[str] = frozenset({
    "id", "language", "patterns", "provenance", "retrieved", "evidence", "imports",
    "package",
})

#: The values of a pattern file's ``evidence:`` (:class:`FrameworkPatternDef`).
_EVIDENCE_KINDS: frozenset[str] = frozenset({"import", "dependency"})
_PATTERN_KEYS: frozenset[str] = frozenset({
    "concept", "decorator", "base_class", "adopts", "parent_base_class", "method_name",
    "symbol_name", "language", "annotation", "parameter_type", "symbol_kind",
    "framework_role", "meta_match", "modifiers", "modifiers_exclude",
    "symbol_path", "qualified_name", "is_test_file", "extract_path", "extract_method",
    "prefix_from_parent", "usage", "extract",
})
_USAGE_KEYS: frozenset[str] = frozenset({"kind", "name", "position"})


@dataclass
class FrameworkPatternDef:
    """Framework pattern definition loaded from YAML.

    Attributes:
        id: Unique framework identifier (e.g., "fastapi", "spring")
        language: The framework's language, or a list of them; ``multi`` for
            a convention file that applies to every language. Each name stands
            for its family (``languages``, :func:`language_family`), and a row
            matches only a symbol (a usage row only a call) written in one of
            them.
        patterns: List of patterns to match
        evidence: ``import`` (the default): in a language whose files import
            the names they use, a symbol takes this file's labels only when an
            import of one of the framework's modules reaches its file
            (:mod:`framework_evidence`). ``dependency``: the framework works by
            where a file is and what it exports, not by an import (Next.js,
            Nuxt, Remix, SvelteKit), and its declared dependency is the
            evidence.
        imports: The module names (or prefixes) whose import is evidence of
            the framework. Empty: the import names the profile knows for the
            framework's detection ids (``profile._import_modules_for_framework``).
        package: ``(ecosystem, name)`` of the package the file is about, from
            its ``package:`` key, or ``None``. Read for a definition that
            consists of community files alone (:attr:`names_only`).
        names_only: The definition is community files alone, for a framework
            hypergumbo does not ship, and they state their package and its
            modules. Such a definition is switched on when the analysed
            project declares that package and imports it
            (``profile.refine_frameworks``), and its rows label ONLY a name
            the code takes from those modules (``_LabelGate``): written
            qualified by one, or imported from one by the file itself. Set by
            :func:`_read_framework_patterns`, never by a file.

    There is no ``linkers`` field: a linker's activation is its
    ``LinkerActivation`` in code, so a YAML list of the linkers a framework
    activates would decide nothing and be a second, unchecked statement of
    the same fact. As an unknown key, ``linkers:`` is refused (WI-hapon).
    """

    id: str
    language: str
    patterns: list[Pattern] = field(default_factory=list)
    evidence: str = "import"
    imports: list[str] = field(default_factory=list)
    package: tuple[str, str] | None = None
    names_only: bool = False
    languages: frozenset[str] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """The languages ``language`` admits (:func:`language_family`), read
        once; a bad ``evidence:`` is refused."""
        self.languages = language_family(self.language)
        if self.evidence not in _EVIDENCE_KINDS:
            raise ValueError(
                f"framework pattern definition {self.id!r}: evidence must be one of "
                f"{sorted(_EVIDENCE_KINDS)}, not {self.evidence!r}"
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FrameworkPatternDef:
        """Create a FrameworkPatternDef from a dict (parsed YAML).

        Args:
            data: Dict with framework pattern data

        Returns:
            FrameworkPatternDef instance
        """
        # A key nothing reads is refused, at each level, naming the file (the
        # loader wraps this ValueError). Silently accepting an unread key
        # would leave the rule that declares it matching nothing (WI-hapon).
        reject_unknown_keys(
            data, _FILE_KEYS, origin="framework pattern definition",
            where="top-level", error=ValueError,
        )
        patterns = []
        for p in data.get("patterns", []):
            reject_unknown_keys(
                p, _PATTERN_KEYS, origin="framework pattern definition",
                where="pattern", error=ValueError,
            )
            # Parse usage pattern spec if present (v1.1.x)
            usage_spec = None
            if "usage" in p:
                usage_data = p["usage"]
                reject_unknown_keys(
                    usage_data, _USAGE_KEYS,
                    origin="framework pattern definition",
                    where="pattern usage", error=ValueError,
                )
                usage_spec = UsagePatternSpec(
                    kind=usage_data.get("kind"),
                    name=usage_data.get("name"),
                    position=usage_data.get("position"),
                )

            patterns.append(Pattern(
                concept=p.get("concept", "unknown"),
                decorator=p.get("decorator"),
                base_class=p.get("base_class"),
                adopts=p.get("adopts"),
                parent_base_class=p.get("parent_base_class"),
                method_name=p.get("method_name"),
                symbol_name=p.get("symbol_name"),
                language=p.get("language"),
                annotation=p.get("annotation"),
                parameter_type=p.get("parameter_type"),
                symbol_kind=p.get("symbol_kind"),
                framework_role=p.get("framework_role"),
                meta_match=p.get("meta_match"),
                modifiers=p.get("modifiers"),
                modifiers_exclude=p.get("modifiers_exclude"),
                symbol_path=p.get("symbol_path"),
                qualified_name=p.get("qualified_name"),
                is_test_file=p.get("is_test_file"),
                extract_path=p.get("extract_path"),
                extract_method=p.get("extract_method"),
                prefix_from_parent=p.get("prefix_from_parent"),
                usage=usage_spec,
                extract=p.get("extract"),
            ))

        return cls(
            id=data.get("id", "unknown"),
            language=data.get("language", "unknown"),
            patterns=patterns,
            evidence=data.get("evidence", "import"),
            imports=[str(m) for m in data.get("imports") or []],
            package=_package_of(data.get("package")),
        )


def _package_of(stated: Any) -> tuple[str, str] | None:
    """A file's ``package:`` as ``(ecosystem, name)``; ``None`` when absent.

    The key is a mapping of exactly ``ecosystem`` and ``name``, both text."""
    if stated is None:
        return None
    if (not isinstance(stated, dict) or set(stated) != {"ecosystem", "name"}
            or not all(isinstance(v, str) and v for v in stated.values())):
        raise ValueError(
            "framework pattern definition: package must give exactly an "
            "ecosystem and a name")
    return stated["ecosystem"], stated["name"]


# Cache for loaded framework patterns, keyed on (frameworks_dir, framework_id).
#
# The key MUST include the resolved directory, because
# ``get_frameworks_dir`` is patchable and a cache keyed on the id alone
# memoizes half the function's input: a lookup made while the dir is patched
# to a tmp path would cache the convention ids (main-functions,
# config-conventions, ...) as None, and every symbol analyzed afterwards in the
# same process would carry zero concepts (INV-kazij).
_PATTERN_CACHE: dict[tuple[str, str], FrameworkPatternDef | None] = {}

# Framework alias mapping: maps detected framework names to pattern file names
# Used when multiple frameworks share a single pattern file
_FRAMEWORK_ALIASES: dict[str, str] = {
    # Go web frameworks -> go-web.yaml
    "gin": "go-web",
    "echo": "go-web",
    "fiber": "go-web",
    "chi": "go-web",
    "gorilla": "go-web",
    "buffalo": "go-web",
    "revel": "go-web",
    "beego": "go-web",
    "iris": "go-web",
    "prometheus-common": "go-web",  # github.com/prometheus/common/route (chi-like)
    "xorm": "go-web",  # xorm.io/xorm (Go ORM used by Forgejo/Gitea)
    # Rust web frameworks -> rust-web.yaml
    "actix-web": "rust-web",
    "axum": "rust-web",
    "rocket": "rust-web",
    "warp": "rust-web",
    "tide": "rust-web",
    "gotham": "rust-web",
    "poem": "rust-web",
    "salvo": "rust-web",
    # Jenkins Stapler URL dispatch -> stapler.yaml
    "jenkins": "stapler",
    # Saturn is built on Giraffe; its rows (``application { }``,
    # ``router { }``, ``controller { }``) are in giraffe.yaml. A Saturn app
    # references the Saturn package only (Giraffe comes with it), so without
    # this it loaded no rows at all.
    "saturn": "giraffe",
    # Java JAX-RS implementations -> jax-rs.yaml
    "dropwizard": "jax-rs",
    "jersey": "jax-rs",
    "resteasy": "jax-rs",
    # INV-fosam: route frameworks whose detection key differs from their YAML
    # basename. Without these, a detected Next.js / AdonisJS / ASP.NET Core /
    # Vert.x / ZIO-HTTP app loads NO route YAML and emits ZERO routes even with
    # a manifest. (test_route_framework_yaml_reachability enforces this
    # structurally.)
    "adonis": "adonisjs",
    "aspnetcore": "aspnet",
    "next": "nextjs",
    "vert.x": "vertx",
    "zio-http": "zio",
    # Lapis runs on OpenResty and its rows (app class and instance, routes,
    # filters) are in openresty.yaml; a Lapis project is detected as
    # ``lapis`` (its rockspec / ``require "lapis"``), and openresty itself
    # is demoted to a dev framework when no production import names it, so
    # without this a Lapis app loaded no YAML at all.
    "lapis": "openresty",
}


def get_frameworks_dir() -> Path:
    """Get the path to the frameworks directory.

    Returns:
        Path to src/hypergumbo_core/frameworks/
    """
    return Path(__file__).parent / "frameworks"


def load_framework_patterns(framework_id: str) -> FrameworkPatternDef | None:
    """Load framework patterns from YAML file.

    Supports framework aliases - multiple detected framework names can map
    to a single pattern file (e.g., "chi" -> "go-web.yaml").

    Args:
        framework_id: Framework identifier (e.g., "fastapi", "chi")

    Returns:
        FrameworkPatternDef if found, None otherwise.
    """
    frameworks_dir = get_frameworks_dir()
    cache_key = (str(frameworks_dir), framework_id)
    kept_work.used(load_framework_patterns, cache_key)
    if cache_key in _PATTERN_CACHE:
        return _PATTERN_CACHE[cache_key]
    with kept_work.filling(load_framework_patterns, cache_key):
        _PATTERN_CACHE[cache_key] = _read_framework_patterns(framework_id, frameworks_dir)
    return _PATTERN_CACHE[cache_key]


def _read_framework_patterns(
    framework_id: str, frameworks_dir: Path,
) -> FrameworkPatternDef | None:
    """What :func:`load_framework_patterns` keeps for ``framework_id``."""
    # Resolve alias if present (e.g., "chi" -> "go-web")
    resolved_id = _FRAMEWORK_ALIASES.get(framework_id, framework_id)

    # ADR-0047 ruling 10 (WI-sofov): the user's own conventions win.
    #
    # A FRAMEWORK DEFINITION IS REPLACED WHOLE, not merged row-by-row like an
    # io_primitives overlay, and the difference is not an inconsistency. An I/O
    # catalogue is a SET OF ROWS keyed by qualified name, so "later wins on
    # collision" is well defined per row. A FrameworkPatternDef is a coherent
    # description of one convention -- its detectors, its route extraction and
    # its usage patterns are written to agree with each other -- and half-merging
    # two of them yields a definition neither author wrote. So a user file for a
    # framework id replaces the shipped one entirely, which is also the only
    # sensible reading for the case this channel exists for: an IN-HOUSE
    # framework hypergumbo has never heard of.
    # A file in the channel names its framework by its ``id:`` or by its
    # file name, so a file whose name says nothing about the framework (one a
    # tool installed under a name of its own) is read too.
    from .plugin_commands import pulled_file_id
    from .yaml_catalogs import declares_vouched

    trusted, community = _user_framework_files({framework_id, resolved_id})
    # A file the reader vouched for came from someone else and holds rows, not
    # a definition: it is trusted like the reader's own and ADDED, so vouching
    # for one pulled Flask row does not discard the Flask definition. The
    # reader vouches by command (``yaml_catalogs.PROVENANCE_VOUCHED``) or by
    # deleting the file's provenance line, which the messages that withhold a
    # community file's rows advise; a pulled file is known by its name, so the
    # second way adds too. A file the reader wrote, under a name of their own
    # and with no provenance line, still replaces.
    def adds(pair: "tuple[Path, dict[str, Any]]") -> bool:
        return declares_vouched(pair[1]) or pulled_file_id(pair[0]) is not None

    own = [pair for pair in trusted if not adds(pair)]
    vouched = [pair for pair in trusted if adds(pair)]
    if own:
        pattern_def: FrameworkPatternDef | None = _framework_def(*own[0])
    else:
        shipped = frameworks_dir / f"{resolved_id}.yaml"
        pattern_def = (_framework_def(shipped, read_catalogue_yaml(
            shipped, what="framework pattern file")) if shipped.exists() else None)
    for path, data in vouched:
        added = _framework_def(path, data)
        pattern_def = added if pattern_def is None else dataclasses.replace(
            pattern_def, patterns=[*pattern_def.patterns, *added.patterns])
    # ADR-0061 ruling 2 for frameworks: a COMMUNITY file never replaces a
    # definition. Its rows are added after the definition's own (the user's
    # or the shipped one), so they can add a match and never remove one, and
    # every other field stays the definition's: ``evidence:`` and ``imports:``
    # say what counts as evidence of the framework for ALL its rows, so taking
    # them from the community file, or resetting them, changes which of the
    # shipped rows match. With no definition at all, the community files
    # together are the definition, under the first one's fields.
    alone = pattern_def is None
    extras = [_channel_community_def(path, data) for path, data in community]
    for extra in extras:
        if pattern_def is None:
            pattern_def = extra
        else:
            pattern_def = dataclasses.replace(
                pattern_def, patterns=[*pattern_def.patterns, *extra.patterns])
    if alone and pattern_def is not None:
        pattern_def = _by_package_use(pattern_def, extras)
    return pattern_def


#: ecosystem -> (a package name as its top module, what joins a module under
#: it). Only ecosystems where the module a program imports is the package's
#: own name: a Maven artifact or a Composer package names no namespace.
_PACKAGE_MODULES: "dict[str, tuple[Callable[[str], str], str]]" = {
    "pypi": (lambda name: re.sub(r"[-.]+", "_", name).lower(), "."),
    "cargo": (lambda name: name.replace("-", "_").lower(), "::"),
    "rubygems": (lambda name: name.lower(), "/"),
    "npm": (lambda name: name, "/"),
    "go": (lambda name: name, "/"),
}
_CASELESS_MODULES = frozenset({"pypi", "cargo", "rubygems"})


def package_key(ecosystem: str, name: str) -> str:
    """A package name as its ecosystem compares names: the rule the sharing
    package's ``applies_to`` conditions are compared by (ADR-0069)."""
    if ecosystem == "pypi":
        return re.sub(r"[-_.]+", "-", name).lower()
    if ecosystem == "cargo":
        return name.replace("_", "-").lower()
    if ecosystem in ("packagist", "rubygems"):
        return name.lower()
    return name


def within_package(ecosystem: str, name: str, module: str) -> bool:
    """Whether ``module`` is the package ``name``'s own top module or one
    under it, by the naming of ``ecosystem``: ``zzfw`` and ``zzfw.web`` for
    the pypi package ``zzfw``, ``@scope/pkg/sub`` for that npm package. False
    for an ecosystem whose packages name no module."""
    form = _PACKAGE_MODULES.get(ecosystem)
    if form is None:
        return False
    top, joiner = form[0](name), form[1]
    if ecosystem in _CASELESS_MODULES:
        module = module.lower()
    return module == top or module.startswith(top + joiner)


def anchored_to_package(
    framework_id: str, package: "tuple[str, str] | None", modules: "Sequence[str]",
) -> bool:
    """THE ANCHORING CHECK (ADR-0069): whether a definition for a framework
    hypergumbo does not ship names the package it is about in a way that can
    be held to. Its id is the package's name, and every module it gives as
    evidence is that package's own (:func:`within_package`), at least one.

    THE NAME IN ONE SPELLING. The id and the stated name are both the form
    the ecosystem compares names by (:func:`package_key`: for pypi,
    lowercase with ``-``). An id is printed, in a survey's framework list and
    in node labels, once the definition is switched on, and by then it is a
    name the analysed project's own manifest declares: the file's author
    chose which package, and nothing else about the word.

    hypergumbo-social asks this at publish and at install; core asks it
    again when it reads a community file, because a file may have been
    copied in by hand."""
    if package is None or not modules:
        return False
    ecosystem, name = package
    return (framework_id == name == package_key(ecosystem, name)
            and all(within_package(ecosystem, name, m) for m in modules))


def own_framework_id(framework_id: str) -> bool:
    """Whether ``framework_id`` is one of hypergumbo's own words: a shipped
    framework file's id, an alias of one, or a convention file's id. Any
    other id in a community file is a word its author chose."""
    return (framework_id in _FRAMEWORK_ALIASES or framework_id in _CONVENTION_PATTERN_IDS
            or (get_frameworks_dir() / f"{framework_id}.yaml").exists())


def _by_package_use(
    pattern_def: FrameworkPatternDef, files: "list[FrameworkPatternDef]",
) -> FrameworkPatternDef:
    """A definition that is community files alone, marked ``names_only``
    when every one of ``files`` states the same package and is anchored to
    it (:func:`anchored_to_package`): then its modules are all of theirs,
    and its evidence is an import whatever a file says. Otherwise
    ``pattern_def`` as it is, which runs only when the user names its id
    (``--frameworks``)."""
    packages = {f.package for f in files}
    if len(packages) != 1 or not all(
            anchored_to_package(f.id, f.package, f.imports) for f in files):
        return pattern_def
    modules = list(dict.fromkeys(m for f in files for m in f.imports))
    return dataclasses.replace(
        pattern_def, evidence="import", imports=modules, names_only=True)


def community_package_definitions() -> "list[FrameworkPatternDef]":
    """The ``names_only`` definitions the user's channel holds: community
    files for an id that no shipped file, alias or convention file has and
    the user has no file of their own for, which state their package and its
    modules. ``profile.refine_frameworks`` switches one on when the analysed
    project declares the package and imports it. In id order."""
    from .catalogue_home import user_channel_files
    from .yaml_catalogs import declares_community

    ids: "set[str]" = set()
    for path in user_channel_files("frameworks"):
        data = read_catalogue_yaml(path, what="framework pattern file")
        declared = data.get("id")
        if declares_community(data) and isinstance(declared, str):
            ids.add(declared)
    found = []
    for framework_id in sorted(ids):
        if own_framework_id(framework_id):
            continue
        definition = load_framework_patterns(framework_id)
        if definition is not None and definition.names_only:
            found.append(definition)
    return found


#: What each file of the user's frameworks channel declares as its ``id:``,
#: kept with the file's identity on disk (inode, size, modification time) so a
#: file that changed is read again. See :func:`_declared_framework_id`.
_DECLARED_IDS: "dict[Path, tuple[tuple[int, int, int], str | None]]" = {}


def _declared_framework_id(path: Path) -> "str | None":
    """The ``id:`` the channel file at ``path`` declares, read once per file.

    WHY. One command asks for hundreds of framework definitions (418 in one
    ``sketch``), and each ask must look at every file of the channel, because
    a file names its framework by its ``id:`` as well as by its file name.
    Parsing every file for every ask is asks x files parses: 125,000 for 300
    files, minutes for the 1,000 a reader of shared catalogues can come to
    hold. The answer to "which id does this file declare" does not depend on
    the ask, so it is kept, and an ask then parses only the files it wants.

    A file is read again when its inode, size or modification time changed,
    and :func:`clear_pattern_cache` forgets every answer. A file that does
    not parse is refused here on every ask, naming it, and nothing is kept
    for it.
    """
    kept_work.used(_declared_framework_id, path)
    stat = path.stat()
    identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    kept = _DECLARED_IDS.get(path)
    if kept is not None and kept[0] == identity:
        return kept[1]
    with kept_work.filling(_declared_framework_id, path):
        declared = read_catalogue_yaml(path, what="framework pattern file").get("id")
        answer = declared if isinstance(declared, str) else None
        _DECLARED_IDS[path] = (identity, answer)
    return answer


#: The files of each frameworks channel directory with the id each declares,
#: kept with the directory's identity (inode, modification time). See
#: :func:`_channel_declared_ids`.
_CHANNEL_IDS: "dict[Path, tuple[tuple[int, int], list[tuple[Path, str | None]]]]" = {}

#: A listing is kept only when its directory last changed longer ago than this.
#: A file system stamps a change with a clock that ticks in steps (milliseconds
#: on ext4, up to two seconds elsewhere), so a file added in the same step as
#: the last change leaves the directory's time as it was.
_UNSETTLED_NS = 2_000_000_000


def _channel_declared_ids() -> "list[tuple[Path, str | None]]":
    """Every file of the user's frameworks channel with the id it declares, in
    channel order.

    WHY IT IS KEPT. Listing the directory and checking each file on disk for
    every definition asked for is asks x files again: 1,118 asks over 1,000
    files were a million checks, 11 s of a 17 s ``sketch``. The listing is
    kept per directory and used again while the directory has the same inode
    and modification time, which adding, removing or replacing a file
    changes. :func:`clear_pattern_cache` forgets it.

    WHEN IT IS NOT KEPT. While the directory changed less than
    ``_UNSETTLED_NS`` ago, every ask lists it and checks each file again: a
    second change in the same clock step could not be told from none.

    WHAT IT DOES NOT SEE. A file rewritten in place, under the same name, to
    declare ANOTHER ``id:`` while a process holds a kept listing keeps its old
    id until the directory changes or the cache is cleared. The file's rows
    are not kept here: an ask parses the files it wants each time.
    """
    from .catalogue_home import user_channel_dir, user_channel_files

    directory = user_channel_dir("frameworks")
    if directory is None:
        return []
    kept_work.used(_channel_declared_ids, directory)
    stat = directory.stat()
    identity = (stat.st_ino, stat.st_mtime_ns)
    kept = _CHANNEL_IDS.get(directory)
    if kept is not None and kept[0] == identity:
        return kept[1]
    with kept_work.filling(_channel_declared_ids, directory):
        listed = [(path, _declared_framework_id(path))
                  for path in user_channel_files("frameworks")]
        if time.time_ns() - stat.st_mtime_ns > _UNSETTLED_NS:
            _CHANNEL_IDS[directory] = (identity, listed)
    return listed


def _user_framework_files(
    wanted: "set[str]",
) -> "tuple[list[tuple[Path, dict[str, Any]]], list[tuple[Path, dict[str, Any]]]]":
    """``(yours, community)``: the user-channel files whose name or ``id:``
    is in ``wanted``, split by their provenance line, each list in channel
    order. A broken file is refused naming it, whatever its name. Which id a
    file declares is read once per file (:func:`_declared_framework_id`) and
    the channel is listed once (:func:`_channel_declared_ids`), so an ask
    parses only the files it wants."""
    from .yaml_catalogs import declares_community

    own: "list[tuple[Path, dict[str, Any]]]" = []
    community: "list[tuple[Path, dict[str, Any]]]" = []
    for path, declared in _channel_declared_ids():
        if path.stem in wanted or (declared is not None and declared in wanted):
            data = read_catalogue_yaml(path, what="framework pattern file")
            (community if declares_community(data) else own).append((path, data))
    return own, community


def community_channel_framework_files() -> "list[tuple[Path, FrameworkPatternDef]]":
    """Every file in the user's ``frameworks.d`` that declares
    ``provenance: community``, each read as its own definition, in channel
    order. ``dead-code-maybe`` uses them to say what each one keeps reachable
    (ADR-0069, ruling of 2026-12-20)."""
    from .catalogue_home import user_channel_files
    from .yaml_catalogs import declares_community

    found: "list[tuple[Path, FrameworkPatternDef]]" = []
    for path in user_channel_files("frameworks"):
        data = read_catalogue_yaml(path, what="framework pattern file")
        if declares_community(data):
            found.append((path, _channel_community_def(path, data)))
    return found


#: The HTTP verbs. The one kind of ``literal:`` text a community file in the
#: user's channel may put into what a row extracts (:func:`community_extract_ok`).
HTTP_VERBS: frozenset[str] = frozenset({
    "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"})

#: The names such a file's ``extract:`` may give a value.
COMMUNITY_EXTRACT_KEYS: frozenset[str] = frozenset({"path", "method"})


def community_extract_ok(extract: "dict[str, str] | None") -> bool:
    """Whether a row's ``extract:`` puts none of its file's own words into
    the output.

    What a row extracts becomes a route: its name, its id, a label in the
    sketch, a line of ``routes``. ``metadata.X`` and ``context_name`` select
    text of the analysed repository, which is the point of a route. A
    ``literal:TEXT`` is text of the FILE, and a key of ``extract:`` is too (it
    becomes a key of the node's concept in the behaviour map). So for a
    community file in the user's channel, a file a stranger may have written,
    the keys are ``path`` and ``method`` and a literal is an HTTP verb, in
    either case. The shipped files are not held to this (they state ``/``,
    ``ALL``, ``RESOURCES`` and their own keys); neither are the user's own.
    """
    for key, expr in (extract or {}).items():
        if key not in COMMUNITY_EXTRACT_KEYS or not isinstance(expr, str):
            return False
        head = expr.split(" | ")[0].strip()
        if head.startswith("literal:") and head[8:].upper() not in HTTP_VERBS:
            return False
    return True


def _channel_community_def(path: Path, data: "dict[str, Any]") -> FrameworkPatternDef:
    """The definition of a community file in the user's channel: its rows
    without those whose ``extract:`` :func:`community_extract_ok` refuses.

    A refused row is NOT APPLIED, and the file's other rows are: a community
    file adds what it can and is never the reason a command stops. A warning
    says how many rows of which file, and how a reader who wants them takes
    the file as their own; it holds the file's path and a count, no word of
    the file."""
    definition = _framework_def(path, data)
    kept = [p for p in definition.patterns if community_extract_ok(p.extract)]
    dropped = len(definition.patterns) - len(kept)
    if not dropped:
        return definition
    import warnings

    from .plugin_commands import vouch_hint

    warnings.warn(
        f"community framework file {path}: {dropped} row(s) not applied: a row "
        "of a community file may extract only path and method, and state no "
        "literal text but an HTTP verb. To use the file in full, read it and "
        "write `provenance: vouched` in place of its `provenance: community` "
        "line: its rows are then yours, added to the framework's other rows. "
        "(With the line deleted, a file under a name of your own is the "
        "framework's whole definition.)"
        + vouch_hint([path]),
        UserWarning, stacklevel=2)
    return dataclasses.replace(definition, patterns=kept)


def _framework_def(path: Path, data: "dict[str, Any]") -> FrameworkPatternDef:
    """``data``, read from ``path``, as a definition; refused naming the file."""
    # A broken file -- the user's or shipped -- is refused naming it
    # (CatalogueError -> exit 2), never a raw parser or AttributeError that
    # surfaces as an internal error with exit 1.
    # ``re.error`` is in LOAD_FAILURES and is not a ValueError: a pattern that
    # does not compile used to pass this net and exit as an internal error.
    with unquoted_if_community(path, data, what="framework pattern file"):
        try:
            return FrameworkPatternDef.from_dict(data)
        except LOAD_FAILURES as exc:
            raise CatalogueError(
                f"framework pattern file {path} could not be read "
                f"({type(exc).__name__}: {exc})."
            ) from exc


def match_patterns(
    symbol: Symbol,
    pattern_defs: list[FrameworkPatternDef],
) -> list[dict[str, Any]]:
    """Match a symbol against framework patterns.

    A pattern file whose ``language:`` names languages is skipped for a
    symbol written in none of them (``FrameworkPatternDef.languages``): a C++
    class deriving from its own ``Task`` is not a celery task.

    Args:
        symbol: Symbol to match
        pattern_defs: List of framework pattern definitions to try

    Returns:
        List of match results (concept dicts). Empty if no matches.
    """
    results = []
    for pattern_def in pattern_defs:
        if pattern_def.languages is not None and symbol.language not in pattern_def.languages:
            continue
        for pattern in pattern_def.patterns:
            for match in pattern.matches_all(symbol):
                match["framework"] = pattern_def.id
                results.append(match)

    return results


def _usage_languages(pattern_def: FrameworkPatternDef) -> frozenset[str] | None:
    """The languages a framework file's usage rows are about, or ``None`` for any.

    The file's ``language:`` (one name or a list), each name widened to its
    family (``FrameworkPatternDef.languages``), as for its definition rows.
    ``multi`` and a missing value name no language.
    """
    return pattern_def.languages


@functools.lru_cache(maxsize=None)
def _call_usage_rows(
    frameworks_dir: str,
) -> tuple[tuple[frozenset[str] | None, re.Pattern[str], re.Pattern[str] | None], ...]:
    """Every ``usage:`` row that names a CALL: its file's languages (``None``:
    any), its compiled name pattern and its position pattern (``None``: any).
    Shipped files and the user's own."""
    from .catalogue_home import user_channel_files

    stems = {path.stem for path in Path(frameworks_dir).glob("*.yaml")}
    for path in user_channel_files("frameworks"):
        stems.add(path.stem)
        declared = read_catalogue_yaml(path, what="framework pattern file").get("id")
        if isinstance(declared, str):
            stems.add(declared)
    loaded = [d for d in map(load_framework_patterns, sorted(stems)) if d is not None]
    return tuple(
        (_usage_languages(pattern_def), spec._name_re, spec._position_re)
        for pattern_def in loaded
        for spec in (pattern.usage for pattern in pattern_def.patterns)
        if spec is not None and spec._name_re is not None
        and (spec._kind_re is None or spec._kind_re.search("call"))
    )


@functools.lru_cache(maxsize=None)
def _names_call(
    frameworks_dir: str, name: str, language: str, position: str | None = None,
) -> bool:
    return any(
        (languages is None or language in languages) and name_re.search(name)
        and (position is None or position_re is None or bool(position_re.search(position)))
        for languages, name_re, position_re in _call_usage_rows(frameworks_dir)
    )


def usage_row_names_call(name: str, language: str, position: str | None = None) -> bool:
    """Whether a ``usage:`` row could match a call named ``name`` in ``language``.

    WHAT IT IS FOR. A usage row can only fire on a ``UsageContext`` the
    analyzer recorded, and an analyzer cannot record one for every call that
    passes a callable: that is every ``xs.map(f)`` of a repository. Before
    this function each analyzer kept its own table of the call names worth
    recording, and a row written for a name outside the table matched nothing
    while its unit test, fed a context built by hand, passed (INV-rolul; the
    164 rows of WI-movur). An analyzer that has found a call handing over a
    LOCAL callable asks here whether any row is written against that name,
    and records the context when one is. The rows are then the only list:
    a new row needs no analyzer change.

    WHAT IT READS. Every framework file, shipped and the user's own, whether
    or not its framework was detected in the repository being analysed (an
    analyzer does not know which were): rows of ``kind`` call (or no kind)
    that give a ``name``. A row without a name names no call. ``language``
    is the analyzer's language; a file whose ``language:`` names other
    languages is not asked, a ``multi`` file or one without a language is
    (:func:`_usage_languages`, as :func:`match_usage_patterns` reads it).

    The answer is the union over files, so it only says a context is worth
    recording. Whether a row then fires is still decided by the detected
    frameworks, the position and the context's language.

    ``position`` (``args[1]``, ``kwargs[with]``), when given, must also
    satisfy the row's ``position`` pattern (a row without one takes any): an
    analyzer that records one context per argument asks per argument.

    Memoised per name; :func:`clear_pattern_cache` forgets it.
    """
    return _names_call(str(get_frameworks_dir()), name, language, position)


def match_usage_patterns(
    ctx: UsageContext,
    pattern_defs: list[FrameworkPatternDef],
    host_languages: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Match a usage context against framework patterns (v1.1.x).

    A usage row matches by the name called, and a name means something only
    in its language: R's ``createServer()`` is not Node's. So a file whose
    ``language:`` names languages is skipped for a context written in none
    of them. Neither side is restricted when it says nothing: a ``multi``
    file, or a context whose file's language is not known.

    Args:
        ctx: UsageContext to match
        pattern_defs: List of framework pattern definitions to try
        host_languages: The languages of the file the context is written in
            (``CandidatePool.host_languages``), or ``None`` when not known
            (or not asked: a direct caller that does not pass it gets no
            language check).

    Returns:
        List of match results (concept dicts). Empty if no matches.
    """
    results = []
    for pattern_def in pattern_defs:
        if host_languages is not None:
            row_languages = _usage_languages(pattern_def)
            if row_languages is not None and not row_languages & host_languages:
                continue
        for pattern in pattern_def.patterns:
            match = pattern.matches_usage(ctx)
            if match:
                match["framework"] = pattern_def.id
                results.append(match)

    return results


def _combine_route_paths(prefix: str | None, suffix: str | None) -> str | None:
    """Combine a route prefix and suffix into a full path.

    Handles normalization:
    - Ensures single leading slash
    - Avoids double slashes at join point
    - Returns None if both are None/empty

    Examples:
        _combine_route_paths("/users", ":id") -> "/users/:id"
        _combine_route_paths("/users", "/:id") -> "/users/:id"
        _combine_route_paths("/users/", ":id") -> "/users/:id"
        _combine_route_paths("users", "profile") -> "/users/profile"
        _combine_route_paths(None, ":id") -> "/:id"
        _combine_route_paths("/users", None) -> "/users"
        _combine_route_paths(None, None) -> None

    Args:
        prefix: Route prefix from parent (e.g., from @Controller)
        suffix: Route suffix from method (e.g., from @Get)

    Returns:
        Combined path, or None if both inputs are None/empty.
    """
    # Normalize prefix: strip leading/trailing slashes
    if prefix:
        prefix = prefix.strip("/")
    else:
        prefix = ""  # pragma: no cover - prefix always has value when called

    # Normalize suffix: strip leading/trailing slashes
    if suffix:
        suffix = suffix.strip("/")
    else:
        suffix = ""  # pragma: no cover - suffix always has value when called

    # Combine with leading slash
    if prefix and suffix:
        return f"/{prefix}/{suffix}"
    elif prefix:  # pragma: no cover - prefix only, no suffix
        return f"/{prefix}"
    elif suffix:  # pragma: no cover - only suffix path
        return f"/{suffix}"
    else:  # pragma: no cover - both empty after strip
        return None


def _build_class_symbol_lookup(
    symbols: list["Symbol"],
) -> dict[tuple[str, str], "Symbol"]:
    """Build a lookup from (file_path, class_name) to class Symbol.

    Used for finding parent class symbols during enrichment.

    Args:
        symbols: All symbols from analysis

    Returns:
        Dict mapping (path, name) to class Symbol
    """
    lookup: dict[tuple[str, str], "Symbol"] = {}
    for sym in symbols:
        if sym.kind == "class":
            lookup[(sym.path, sym.name)] = sym
    return lookup


def _get_parent_class_name(symbol: "Symbol") -> str | None:
    """Extract parent class name from a method symbol.

    Parses the qualified name (e.g., "UserController.findOne" -> "UserController").

    Args:
        symbol: A method symbol

    Returns:
        Parent class name, or None if not a method or can't be determined.
    """
    if symbol.kind not in ("method", "function"):
        return None  # pragma: no cover - only called for method/function symbols

    # Try qualified_name (ADR-0032) first, fall back to name.
    name = symbol.qualified_name or symbol.name
    if "." in name:
        return name.rsplit(".", 1)[0]
    return None


def _get_concept_path_from_symbol(symbol: "Symbol", concept_name: str) -> str | None:
    """Get the path from a specific concept on a symbol.

    Args:
        symbol: The symbol to check
        concept_name: The concept to look for (e.g., "controller")

    Returns:
        The path from the concept, or None if not found.
    """
    if not symbol.meta:  # pragma: no cover - defensive for symbols without meta
        return None

    concepts = symbol.meta.get("concepts", [])
    for concept in concepts:
        if not isinstance(concept, dict):
            continue
        if concept.get("concept") == concept_name:
            return concept.get("path")
    return None  # pragma: no cover - concept not found on parent


def _class_named_by(return_type: object) -> str | None:
    """The class name a ``Symbol.meta["return_type"]`` names, for a lookup by
    class name: the type as written without its type arguments
    (``SubResource<User>`` is ``SubResource``); ``None`` for no value."""
    if not isinstance(return_type, str) or not return_type:
        return None
    return without_type_arguments(return_type)


def _apply_subresource_locator_paths(
    symbols: list["Symbol"],
    class_lookup: dict[tuple[str, str], "Symbol"],
) -> None:
    """Propagate accumulated path prefixes through JAX-RS subresource locator chains.

    Subresource locators are methods with a ``resource_path`` concept (from @Path)
    but NO ``route`` concept (no @GET/@POST).  Their return type references another
    resource class whose route methods should inherit the full accumulated path.

    Algorithm:
    1. Build a class-by-name lookup (cross-file).
    2. Find subresource locator methods (have resource_path, no route, have return_type).
    3. Accumulate the full path: parent class path + method path.
    4. Update the target class's route methods by prepending the accumulated path.

    Handles multi-level chains with cycle detection and depth limit.
    """
    # Build cross-file class name → Symbol lookup
    class_by_name: dict[str, "Symbol"] = {}
    for sym in symbols:
        if sym.kind == "class":
            class_by_name[sym.name] = sym

    # Build method → parent class name lookup
    methods_by_class: dict[str, list["Symbol"]] = {}
    for sym in symbols:
        if sym.kind in ("method", "function") and sym.meta:
            parent_name = _get_parent_class_name(sym)
            if parent_name:
                methods_by_class.setdefault(parent_name, []).append(sym)

    # Find subresource locator methods
    locators: list[tuple["Symbol", str, str]] = []  # (method, accumulated_path, return_type)
    for sym in symbols:
        if sym.kind not in ("method", "function") or not sym.meta:
            continue

        concepts = sym.meta.get("concepts", [])
        has_resource_path = False
        has_route = False
        path_value = None

        for c in concepts:
            if not isinstance(c, dict):
                continue
            if c.get("concept") == "resource_path":
                has_resource_path = True
                path_value = c.get("path", "")
            elif c.get("concept") == "route":
                has_route = True

        if has_resource_path and not has_route:
            return_type = sym.meta.get("return_type")
            # When return type is generic (Object), use inferred type from
            # "return new X(...)" in the method body.  Common in JAX-RS
            # subresource locators (keycloak: token() returns Object but
            # body constructs TokenEndpoint).
            if return_type == "Object":
                return_type = sym.meta.get("inferred_return_type", return_type)
            # The type as written keeps its type arguments
            # (``SubResource<User>``); the class is looked up by its name.
            return_type = _class_named_by(return_type)
            if return_type and return_type != "Object":
                # Get parent class's resource_path
                parent_name = _get_parent_class_name(sym)
                if parent_name:
                    parent_sym = class_lookup.get((sym.path, parent_name))
                    parent_path = None
                    if parent_sym:
                        parent_path = _get_concept_path_from_symbol(
                            parent_sym, "resource_path",
                        )
                    accumulated = _combine_route_paths(parent_path, path_value)
                    if accumulated:
                        locators.append((sym, accumulated, return_type))

    if not locators:
        return

    # Propagate accumulated paths to target class route methods
    # Handle multi-level chains (depth limit 10)
    # Only seed root-level locators (whose parent class is NOT a target of
    # another locator).  Chain iteration discovers mid-level locators with
    # the correct accumulated prefix from their upstream locator.
    target_classes = {ret for _, _, ret in locators}
    propagated_prefixes: dict[str, str] = {}  # class_name -> accumulated prefix
    for method, accumulated_path, return_type in locators:
        parent_name = _get_parent_class_name(method)
        if parent_name not in target_classes:
            propagated_prefixes[return_type] = accumulated_path

    # Iteratively resolve chained locators (A -> B -> C)
    for _depth in range(10):
        new_prefixes: dict[str, str] = {}
        for class_name, prefix in propagated_prefixes.items():
            class_methods = methods_by_class.get(class_name, [])
            for method in class_methods:
                if not method.meta:  # pragma: no cover - defensive
                    continue
                concepts = method.meta.get("concepts", [])
                for c in concepts:
                    if not isinstance(c, dict):  # pragma: no cover - defensive for string concepts
                        continue
                    if c.get("concept") == "resource_path" and not any(
                        isinstance(cc, dict) and cc.get("concept") == "route" for cc in concepts
                    ):
                        ret = _class_named_by(method.meta.get("return_type"))
                        if ret and ret not in propagated_prefixes:
                            method_path = c.get("path", "")
                            new_accumulated = _combine_route_paths(prefix, method_path)
                            if new_accumulated:
                                new_prefixes[ret] = new_accumulated
        if not new_prefixes:
            break
        propagated_prefixes.update(new_prefixes)

    # Now update route concepts on target class methods
    for class_name, prefix in propagated_prefixes.items():
        target_class = class_by_name.get(class_name)
        target_class_path = _get_concept_path_from_symbol(
            target_class, "resource_path",
        ) if target_class else None

        # Combine subresource prefix with target class's own resource_path
        if target_class_path is not None:
            full_class_prefix = _combine_route_paths(prefix, target_class_path)
        else:
            full_class_prefix = prefix

        class_methods = methods_by_class.get(class_name, [])
        for method in class_methods:
            if not method.meta:  # pragma: no cover - defensive
                continue
            concepts = method.meta.get("concepts", [])

            # Get the method's own @Path (resource_path concept), if any
            method_own_path = None
            for c in concepts:
                if not isinstance(c, dict):  # pragma: no cover - defensive for string concepts
                    continue
                if c.get("concept") == "resource_path":
                    method_own_path = c.get("path")
                    break

            for c in concepts:
                if not isinstance(c, dict):  # pragma: no cover - defensive for string concepts
                    continue
                if c.get("concept") == "route":
                    current_path = c.get("path")
                    if current_path:
                        # Phase 2 already set a path (parent class path + method path)
                        # Replace the target class prefix with the full subresource prefix
                        if target_class_path:
                            stripped = target_class_path.strip("/")
                            current_stripped = current_path.lstrip("/")
                            if current_stripped.startswith(stripped):
                                remainder = current_stripped[len(stripped):]
                                method_segment = remainder.lstrip("/")
                            else:  # pragma: no cover - defensive
                                method_segment = current_path
                        else:  # pragma: no cover - defensive
                            method_segment = current_path
                        # If stripping left nothing but method has its own
                        # @Path, Phase 3 only prepended parent path — we need
                        # to re-attach the method's own path segment.
                        if not method_segment and method_own_path is not None:  # pragma: no cover - Phase 2 now includes method @Path
                            method_segment = method_own_path
                        c["path"] = _combine_route_paths(
                            full_class_prefix, method_segment,
                        )
                    elif method_own_path is not None:  # pragma: no cover - Phase 2 now sets path from method @Path
                        # Route has no path but method has @Path annotation
                        c["path"] = _combine_route_paths(
                            full_class_prefix, method_own_path,
                        )
                    else:
                        # No method path at all; use just the class prefix
                        c["path"] = full_class_prefix


# Convention pattern YAMLs applied to every repo regardless of framework
# detection (main() entry points, test frameworks, naming heuristics, library
# exports, ...). Shared by ``enrich_symbols`` (which applies them) and
# ``_test_excluded_concepts`` (which scans them for the WI-bosab test-file
# exclusion markers) so the list has a single source of truth.
_CONVENTION_PATTERN_IDS: tuple[str, ...] = (
    "main-functions",
    "test-frameworks",
    "language-conventions",
    "config-conventions",
    "naming-conventions",
    "library-exports",
    "logging-conventions",
    "go-encoding-callbacks",
    "go-net-http",
    "node-http",
    "python-http-server",
    "otp",
)


def _test_excluded_concepts() -> frozenset[str]:
    """Concept names whose pattern declared ``is_test_file: false`` (WI-bosab).

    These concepts are stripped from test-file symbols by
    ``strip_test_file_only_concepts``. The markers live in the always-loaded
    convention YAMLs (naming-conventions.yaml today), so this scans that set
    rather than every framework file. Cheap (the pattern defs are cached) and
    called once per run, so it is recomputed rather than memoized — memoization
    would survive across the pattern-cache clears that tests rely on.
    """
    excluded: set[str] = set()
    for convention_id in _CONVENTION_PATTERN_IDS:
        pattern_def = load_framework_patterns(convention_id)
        if pattern_def is None:  # pragma: no cover - convention files always exist
            continue
        for pattern in pattern_def.patterns:
            if pattern.is_test_file is False:
                excluded.add(pattern.concept)
    return frozenset(excluded)


def strip_test_file_only_concepts(symbols: list[Symbol]) -> int:
    """Drop concepts declared ``is_test_file: false`` from test-file symbols.

    WI-bosab: naming-convention concepts (``service_by_name``,
    ``controller_by_name``, ``handler_by_name``) fire on a class purely by its
    name, so a test fixture like ``class MyService`` in ``tests/`` would be
    mislabeled a production service. The concept-enrichment pass (``enrich_symbols``) runs
    BEFORE supply-chain classification in the pipeline (linker-produced symbols
    must be classified too), so ``Symbol.is_test_file`` — the canonical
    supply-chain *test-code* verdict (the narrow role flag, spec §14; distinct
    from the broader ``paths.is_test_file`` ranking/scan heuristic that keys
    entrypoint deprioritization — WI-popok KEEP verdict) — is not yet set when
    concepts are attached. This
    post-classification pass honors it: any concept that SOME loaded pattern
    declares ``is_test_file: false`` is removed from a symbol the classifier
    marked ``is_test_file``. The key is the concept NAME, not the producing
    rule (``_test_excluded_concepts``): once the always-loaded
    python-http-server.yaml declares ``route_handler`` test-excluded, a
    flask-restful or falcon fixture's handler in ``tests/`` loses the concept
    too (WI-losij), which is
    the intended reading -- a test's handler is not the program's ingress --
    and a comment on each of those rules says so. Returns the number of
    concepts stripped.
    """
    excluded = _test_excluded_concepts()
    if not excluded:  # pragma: no cover - the convention corpus always declares some
        return 0
    stripped = 0
    for symbol in symbols:
        if not symbol.is_test_file:
            continue
        meta = symbol.meta
        if not meta:
            continue
        # ``concepts`` is a merge_union key, so a removal goes through the
        # filter_meta_key chokepoint: write_meta_key would union the stripped
        # concepts straight back in, and a direct assignment through a local
        # alias of symbol.meta would bypass the chokepoint unseen (INV-hazov).
        stripped += filter_meta_key(
            meta,
            "concepts",
            lambda c: not (isinstance(c, dict) and c.get("concept") in excluded),
        )
    return stripped


def _dedup_route_marker_concepts(
    meta: dict[str, Any], matches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """INV-vokak: keep a route symbol's route fact in exactly ONE home.

    When *meta* already carries the ADR-0027 route marker
    (``framework_role == 'route'``), a def-based framework pattern
    (rails/phoenix/sinatra/laravel ``framework_role: '^route$'``) would append
    a redundant *path-less* ``concept=route`` carrying only a framework — a
    dual-carry state that orphans the framework from the marker (``route_of``'s
    framework-UNION merely tolerates it at the accessor; the incoherent data
    persists). This lifts such a concept's framework onto the marker's
    canonical ``route_framework`` home (first-wins, never clobbering an
    existing value) and drops the concept, so the route fact stays
    single-homed. Symbols without the marker, non-route concepts, and route
    concepts that carry a ``path`` (usage-based, not redundant) are untouched.
    """
    if meta.get("framework_role") != "route":
        return matches
    kept: list[dict[str, Any]] = []
    for concept in matches:
        if (
            isinstance(concept, dict)
            and concept.get("concept") == "route"
            and not concept.get("path")
        ):
            framework = concept.get("framework")
            if framework and not meta.get("route_framework"):
                meta["route_framework"] = framework
            continue
        kept.append(concept)
    return kept


#: ADR-0027 route-family marker roles: synthetic declaration symbols an
#: analyzer mints for a route registration (``get "/x", C, :a``), a mounted
#: sub-router, or an included route table. They are named after the route
#: ("GET /users"), not after anything a consumer could import.
_ROUTE_FAMILY_ROLES = frozenset({"route", "route_mount", "route_include"})


def _drop_library_export_on_route_marker(
    meta: dict[str, Any], matches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """INV-liraj: a route-family marker is never a library export.

    The definition-based ``library_export`` patterns in library-exports.yaml
    key on symbol kind + a name/modifier convention, and a route marker is
    ``kind="function"``, so it matches them by accident: the Elixir pattern
    takes every non-``defp`` function (the marker has no ``private``
    modifier), the Go pattern every uppercase-initial name ("GET /users").
    ``library_export`` means "externally importable public API"; nothing can
    import a route registration. Left in place the concept would leak into
    ``meta.concepts`` and, through first-emitted-wins dedup, displace the
    marker's HTTP_ROUTE entrypoint, filing routes as library exports. Dropped
    here — the one point every definition-based match
    passes through — rather than per-language in the YAML, because the YAML
    matcher has no ``framework_role`` exclusion and every current and future
    language's export convention would need its own.
    """
    if meta.get("framework_role") not in _ROUTE_FAMILY_ROLES:
        return matches
    return [c for c in matches if c.get("concept") != "library_export"]


def _concept_keys(symbol: Symbol) -> set[str]:
    """The symbol's concepts, as comparable strings."""
    concepts = (symbol.meta or {}).get("concepts") or []
    return {json.dumps(c, sort_keys=True, default=str) for c in concepts if isinstance(c, dict)}


def _report_new_concepts(
    symbols: list[Symbol], before: dict[int, set[str]],
    pattern_defs: list[Any], report: dict[str, int],
) -> None:
    """Count, per loaded YAML, the symbols that gained a concept from it."""
    for pattern_def in pattern_defs:
        report.setdefault(pattern_def.id, 0)
    for symbol in symbols:
        frameworks = set()
        for key in _concept_keys(symbol) - before.get(id(symbol), set()):
            fw = json.loads(key).get("framework")
            if fw in report:
                frameworks.add(fw)
        for fw in frameworks:
            report[fw] += 1


def _evidence_modules(pattern_def: FrameworkPatternDef) -> frozenset[str]:
    """The modules whose import is evidence of ``pattern_def``'s framework:
    its ``imports:``, else the import names the profile has for every
    detection id that loads this file (its own and its aliases')."""
    if pattern_def.imports:
        return frozenset(m.lower() for m in pattern_def.imports)
    from .profile import _import_modules_for_framework

    ids = {pattern_def.id} | {
        alias for alias, target in _FRAMEWORK_ALIASES.items() if target == pattern_def.id
    }
    return frozenset(m for fw in sorted(ids) for m in _import_modules_for_framework(fw))


#: The match keys holding the text a row matched that may name a module.
_QUALIFIABLE_MATCH_KEYS = (
    "matched_decorator", "matched_annotation", "matched_base_class",
    "matched_parent_base_class", "matched_parameter_type",
)


def _qualified_by(
    match: dict[str, Any], modules: frozenset[str], called: str | None = None,
) -> bool:
    """Whether the text a row matched is written qualified by one of
    ``modules`` (``actix_web::get``, ``celery.Task``): the name then comes
    from the framework without an import of it. ``called``, the callee a
    usage row matched, is read the same way when given."""
    from .profile import _module_match_kind

    for text in (called, *(match.get(key) for key in _QUALIFIABLE_MATCH_KEYS)):
        if isinstance(text, str) and any(
            _module_match_kind(text, m) == "prefix" for m in modules
        ):
            return True
    return False


def _matched_name(match: dict[str, Any], called: str | None) -> str | None:
    """The name a label rests on, as the file binds it: the root of the
    callee a usage row matched, else of the decorator, base class,
    annotation or parameter type a definition row matched (``celery`` of
    ``celery.task``, ``Task`` of ``Task``); ``None`` for a row that matched
    no name of the file (a symbol's own name, its kind)."""
    texts = [called] if called else [match.get(k) for k in _QUALIFIABLE_MATCH_KEYS]
    for text in texts:
        if isinstance(text, str) and text:
            return _NAME_ROOT.split(text, maxsplit=1)[0] or None
    return None


#: What ends the root of a dotted, ``::``-qualified or called name.
_NAME_ROOT = re.compile(r"::|[.(\[]")


class _LabelGate:
    """Which framework labels the evidence of the symbol's file admits
    (:mod:`framework_evidence`): the file-level half of the rule that a
    framework label needs an import or a declared dependency.

    Asked for every label :func:`enrich_symbols` would write. It admits a
    label when no import graph was given (a caller with symbols only), when
    the label's pattern file asks for no import (a convention file of
    ``_CONVENTION_PATTERN_IDS``, ``evidence: dependency``, or a file whose
    framework has no module the profile or the file names), when the
    symbol's language takes names by convention (``unit_of`` is ``None``),
    when the matched text is qualified by one of the framework's modules,
    and otherwise only when an import of one of them reaches the file's unit:
    the unit's own import, or in a language of ``NAMED_CHAIN_LANGUAGES`` an
    import of the matched name from a file that has one
    (:func:`_matched_name`, ``ImportEvidence.carries``), or in the others an
    import of such a file.
    Each framework's reach is computed on first use, then a label costs a
    lookup.

    THE PAGE GLOBAL. A file of the JavaScript family may call through an
    object no import brings: ``window.<name>.ipcRenderer.on(...)`` in an
    Electron renderer, where ``<name>`` is what a preload file of the
    repository hands to the page (``contextBridge.exposeInMainWorld('<name>',
    ...)``; the JS analyzer records the literal names in the exposure's
    ``metadata["bridge_names"]``). Such a call reaches what the exposing
    file's unit reaches itself (hop 0). The bare ``<name>.`` is a name of the
    file's own (an import, a parameter, a local) and is not followed.
    """

    def __init__(
        self, pattern_defs: list[FrameworkPatternDef], symbols: list[Symbol],
        edges: list[Edge] | None, usage_contexts: list[UsageContext] | None = None,
    ) -> None:
        self._evidence = ImportEvidence(symbols, edges) if edges is not None else None
        #: a name handed to the page's ``window`` -> the files that hand it
        self._page_globals: dict[str, set[str]] = {}
        for ctx in usage_contexts or ():
            if ctx.context_name == "contextBridge.exposeInMainWorld":
                for name in (ctx.metadata or {}).get("bridge_names") or ():
                    self._page_globals.setdefault(name, set()).add(ctx.path)
        self._needs_import: dict[str, tuple[frozenset[str], frozenset[str] | None]] = {}
        #: a ``names_only`` definition's id -> its modules (lowercased)
        self._names_only: dict[str, frozenset[str]] = {}
        for pattern_def in pattern_defs:
            if pattern_def.names_only:
                self._names_only[pattern_def.id] = frozenset(
                    m.lower() for m in pattern_def.imports)
                continue
            if (
                pattern_def.id in _CONVENTION_PATTERN_IDS
                or pattern_def.evidence == "dependency"
            ):
                continue
            modules = _evidence_modules(pattern_def)
            if modules:
                self._needs_import[pattern_def.id] = (modules, pattern_def.languages)
        self._reach: dict[str, dict[str, int]] = {}

    def file_language(self, path: str) -> str | None:
        """The language of the file ``path``: its symbols', else its extension's."""
        language = self._evidence.language_of(path) if self._evidence else None
        return language or get_language(Path(path))

    def admits(
        self, match: dict[str, Any], path: str, language: str | None,
        called: str | None = None,
    ) -> bool:
        """Whether the label ``match`` may be written on a symbol of ``path``
        (in ``language``); ``called`` is the callee a usage row matched."""
        framework = match.get("framework", "")
        only = self._names_only.get(framework)
        if only is not None:
            return self._takes_the_name_from(only, match, path, language, called)
        if self._evidence is None:
            return True
        needs = self._needs_import.get(framework)
        if needs is None:
            return True
        unit = unit_of(path, language)
        if unit is None:
            return True
        modules, languages = needs
        if _qualified_by(match, modules):
            return True
        reach = self._reach.get(framework)
        if reach is None:
            reach = self._reach[framework] = self._evidence.reach(modules, languages)
        hops = reach.get(unit)
        if hops is None:
            return self._through_page_global(called, reach)
        if hops == 0 or language not in NAMED_CHAIN_LANGUAGES:
            return True
        name = _matched_name(match, called)
        return name is not None and self._evidence.carries(unit, name, reach)

    def _takes_the_name_from(
        self, modules: frozenset[str], match: dict[str, Any], path: str,
        language: str | None, called: str | None,
    ) -> bool:
        """The rule for a ``names_only`` definition (community files for a
        framework hypergumbo does not ship): the label rests on a name the
        code takes from the package's ``modules``, never on the file merely
        importing the package.

        Admitted: text written qualified by a module (``pkg.route``), and a
        name whose root the file itself imports from one (``from pkg import
        route``; ``from pkg.web import View``). Not admitted: a name reached
        through a value (``app = pkg.App()`` then ``@app.route``), a name
        the file renames on import, a row that matched no name of the file,
        a caller with no import graph, and a language whose names come by
        convention. A stranger's file then cannot label code that does not
        use its package by name, however wide its patterns are."""
        if _qualified_by(match, modules, called):
            return True
        if self._evidence is None:
            return False
        unit = unit_of(path, language)
        name = _matched_name(match, called)
        return (unit is not None and name is not None
                and self._evidence.binds(unit, name, modules))

    def _through_page_global(self, called: str | None, reach: dict[str, int]) -> bool:
        """Whether ``called`` goes through ``window.<name>.`` that a file
        reaching the framework itself hands to the page (the class
        docstring)."""
        if not called or not called.startswith("window."):
            return False
        name = called.split(".", 2)[1]
        return any(reach.get(path) == 0 for path in self._page_globals.get(name, ()))


class _FallbackNames:
    """Phase 3's name fallback: the symbol a ``view_name`` names when the
    context's ``symbol_ref`` is unset.

    The candidates are ``reference_candidates``': the symbols of the
    context's host languages, in source order. Among them a symbol whose
    ``qualified_name`` equals the reference is that symbol; otherwise the
    reference's last dotted component is matched against the last component
    of each ``name``, a function or method before anything else, and the
    first in source order among equals. (It was one table over every symbol
    of every language, last callable wins, in ``symbols`` order.)
    """

    def __init__(self, symbols: list[Symbol]) -> None:
        self._pool = CandidatePool(symbols)
        self._tables: dict[
            frozenset[str] | None, tuple[dict[str, Symbol], dict[str, Symbol]],
        ] = {}

    def _table(
        self, languages: frozenset[str] | None,
    ) -> tuple[dict[str, Symbol], dict[str, Symbol]]:
        table = self._tables.get(languages)
        if table is None:
            by_qualified: dict[str, Symbol] = {}
            by_simple: dict[str, Symbol] = {}
            callable_simple: set[str] = set()
            for s in self._pool.candidates(languages):
                # ADR-0032: read typed Symbol.qualified_name field
                if s.qualified_name:
                    by_qualified.setdefault(s.qualified_name, s)
                simple = s.name.rsplit(".", 1)[-1]
                if s.kind in ("function", "method"):
                    if simple not in callable_simple:
                        callable_simple.add(simple)
                        by_simple[simple] = s
                else:
                    by_simple.setdefault(simple, s)
            table = self._tables[languages] = (by_qualified, by_simple)
        return table

    def host_languages(self, path: str) -> frozenset[str] | None:
        """The languages of the file ``path`` (``CandidatePool.host_languages``)."""
        return self._pool.host_languages(path)

    def lookup(self, view_name: str, path: str) -> Symbol | None:
        """The symbol ``view_name``, written in the file ``path``, names."""
        by_qualified, by_simple = self._table(self._pool.host_languages(path))
        found = by_qualified.get(view_name)
        if found is None:
            found = by_simple.get(view_name.rsplit(".", 1)[-1])
        return found


def enrich_symbols(
    symbols: list[Symbol],
    detected_frameworks: set[str],
    usage_contexts: list[UsageContext] | None = None,
    report: dict[str, int] | None = None,
    edges: list[Edge] | None = None,
) -> list[Symbol]:
    """Enrich symbols with framework concept metadata.

    A label is written only with its evidence (:mod:`framework_evidence`):
    the symbol is in one of the pattern file's languages (``match_patterns``,
    ``match_usage_patterns``), and, when ``edges`` (the analysis' edges, of
    which the ``imports`` are read) are given, an import of the framework
    reaches the symbol's file, or for a usage row the file the call is
    written in (``_LabelGate``). The repository-level half, a declared
    dependency or a production import, is ``detected_frameworks``'.

    Enrichment phases (the language-convention YAMLs in
    ``_CONVENTION_PATTERN_IDS`` are always loaded and merged into the
    detected frameworks' patterns before phase 1, not run as a phase):
    1. Definition-based: Match against decorators, base classes, annotations
    1.5. APIRouter prefix composition: Prepend ``router_prefix`` to route paths
    2. Parent path inheritance: Combine paths from parent concepts (prefix_from_parent)
    2b. JAX-RS subresource locator path chaining
    3. Usage-based: Match against UsageContext records for call-based frameworks

    Args:
        symbols: Symbols to enrich
        detected_frameworks: Set of detected framework IDs
        usage_contexts: List of UsageContext records for usage-based matching (v1.1.x)
        report: When given, filled with ``{pattern YAML id: symbols that gained
            a concept from it}`` for EVERY YAML loaded, zeros included, so a
            consumer can tell "loaded and matched nothing" (0) from "not loaded"
            (absent) (WI-tivif).
        edges: The analysis' edges, for the file-level import evidence.
            ``None`` (a caller with symbols only) asks for none.

    Returns:
        Same symbols, possibly with updated metadata.
        Note: Modifies symbols in place and returns same list.
    """
    # Load patterns for detected frameworks. SORTED: the set's own order is the
    # hash seed's, and the order of the pattern files is the order of every
    # symbol's concepts and of the report's keys, both of which reach the map.
    pattern_defs = []
    for fw_id in sorted(detected_frameworks):
        pattern_def = load_framework_patterns(fw_id)
        if pattern_def:
            pattern_defs.append(pattern_def)

    # Always load language convention patterns
    # These are applied regardless of framework detection:
    # - main-functions.yaml: main() entry points across languages
    # - test-frameworks.yaml: test function detection across frameworks
    # - language-conventions.yaml: CUDA, WGSL, COBOL, LaTeX, Starlark patterns
    # - config-conventions.yaml: NPM, Maven, Cargo dependency patterns
    # - naming-conventions.yaml: Controller, Handler, Service naming heuristics (0.70)
    # - library-exports.yaml: JS/TS index exports, Go exported symbols, Elixir modules
    # - logging-conventions.yaml: Logger classes, factory methods, log bridges
    # - go-encoding-callbacks.yaml: Go MarshalJSON/UnmarshalYAML/etc. methods (WI-pimig)
    # - go-net-http.yaml: Go http.Handler implementations, ServeHTTP (WI-jonin)
    # - node-http.yaml: bare-Node http.createServer / Apollo startStandaloneServer (WI-tisam)
    # - python-http-server.yaml: http.server do_<VERB> handlers on a
    #   BaseHTTPRequestHandler subclass (WI-losij)
    for convention_id in _CONVENTION_PATTERN_IDS:
        convention_patterns = load_framework_patterns(convention_id)
        if convention_patterns:
            pattern_defs.append(convention_patterns)

    if not pattern_defs:  # pragma: no cover - main-functions.yaml is always loaded
        return symbols

    # WI-tivif: what each symbol carried BEFORE enrichment, so the report
    # credits a YAML only with concepts this call added (an analyzer may have
    # stamped concepts of its own already).
    before = (
        {id(s): _concept_keys(s) for s in symbols} if report is not None else {}
    )

    # Build lookups for parent resolution and name-based fallback
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    # The name fallback of phase 3 (INV-002), built per candidate language
    # set on first use.
    fallback_names = _FallbackNames(symbols)
    class_lookup = _build_class_symbol_lookup(symbols)

    # Collect patterns that use prefix_from_parent (for phase 2)
    patterns_with_prefix: list[tuple[Pattern, str]] = []  # (pattern, framework_id)
    for pattern_def in pattern_defs:
        for pattern in pattern_def.patterns:
            if pattern.prefix_from_parent:
                patterns_with_prefix.append((pattern, pattern_def.id))

    gate = _LabelGate(pattern_defs, symbols, edges, usage_contexts)
    # The pattern files each language may match, so a symbol is tried
    # against its own language's files only.
    defs_by_language: dict[str | None, list[FrameworkPatternDef]] = {}

    # Phase 1: Definition-based matching (decorators, base classes, annotations)
    for symbol in symbols:
        language = symbol.language
        language_defs = defs_by_language.get(language)
        if language_defs is None:
            language_defs = defs_by_language[language] = [
                d for d in pattern_defs if d.languages is None or language in d.languages
            ]
        matches = [
            m for m in match_patterns(symbol, language_defs)
            if gate.admits(m, symbol.path, language)
        ]
        if matches:
            # Add matched concepts to symbol metadata
            if symbol.meta is None:  # pragma: no cover - patterns require meta to match
                symbol.meta = {}
            # INV-vokak: keep a route symbol's route fact in ONE home — a
            # def-based route pattern must not append a redundant path-less
            # concept=route onto an already-marked marker (dual-carry orphans
            # the framework). Lift the framework onto route_framework and drop
            # the redundant concept before stamping.
            # The matches are unioned into existing concepts, not assigned
            # over them: a concept the ANALYZER already stamped (python's
            # ``main_guard``, bash's ``shell_script``, go's ``middleware``)
            # stays true when a framework pattern also matches (INV-hazov).
            # INV-liraj: and a route marker is not importable API, so the
            # accidental library_export match is dropped too.
            write_meta_key(
                symbol.meta, "concepts",
                _drop_library_export_on_route_marker(
                    symbol.meta,
                    _dedup_route_marker_concepts(symbol.meta, matches),
                ),
            )

    # Phase 1.5: APIRouter prefix composition
    # When a Python function has router_prefix in its metadata (from a prefixed
    # APIRouter), compose the prefix with any route concept paths extracted from
    # its decorators (e.g., @v2_router.get("/models") with prefix="/v2"
    # becomes path="/v2/models").
    for symbol in symbols:
        if not symbol.meta:
            continue
        router_prefix = symbol.meta.get("router_prefix")
        if not router_prefix or "concepts" not in symbol.meta:
            continue
        for concept in symbol.meta["concepts"]:
            if concept.get("concept") == "route" and "path" in concept:
                concept["path"] = _combine_route_paths(router_prefix, concept["path"])

    # Phase 2: Parent path inheritance (v1.3.x prefix_from_parent)
    # After all symbols have their concepts, resolve parent prefixes
    if patterns_with_prefix:
        for symbol in symbols:
            if not symbol.meta or "concepts" not in symbol.meta:  # pragma: no cover
                continue

            for concept in symbol.meta["concepts"]:
                # Find the pattern that produced this concept
                matched_pattern = None
                for pattern, fw_id in patterns_with_prefix:
                    if (
                        pattern.concept == concept.get("concept")
                        and fw_id == concept.get("framework")
                    ):
                        matched_pattern = pattern
                        break

                if not matched_pattern or not matched_pattern.prefix_from_parent:
                    continue

                # Find parent class symbol
                parent_class_name = _get_parent_class_name(symbol)
                if not parent_class_name:
                    continue

                parent_symbol = class_lookup.get((symbol.path, parent_class_name))
                if not parent_symbol:
                    continue  # pragma: no cover - parent class not found in file

                # Get the path from the parent's matching concept
                parent_path = _get_concept_path_from_symbol(
                    parent_symbol, matched_pattern.prefix_from_parent
                )

                # Always combine paths when we have a parent - this ensures
                # leading slash normalization even when parent path is empty.
                # Examples:
                #   @Controller('users') + @Get(':id') -> /users/:id
                #   @Controller() + @Get('test') -> /test
                #   @Controller('users') + @Get() -> /users
                method_path = concept.get("path")
                # JAX-RS: route concept from @GET has no path, but the method
                # may have its own @Path("/{id}") producing a resource_path
                # concept.  Combine: class @Path + method @Path + @GET.
                if not method_path and matched_pattern.prefix_from_parent:
                    own_resource_path = _get_concept_path_from_symbol(
                        symbol, matched_pattern.prefix_from_parent
                    )
                    if own_resource_path:
                        method_path = own_resource_path
                # Only skip if parent_path is None (no concept) vs "" (empty concept)
                if parent_path is not None:
                    combined_path = _combine_route_paths(parent_path, method_path)
                    if combined_path:
                        concept["path"] = combined_path
                elif method_path:
                    # No parent class path, but method has its own @Path
                    concept["path"] = _combine_route_paths(None, method_path)

    # Phase 2b: JAX-RS subresource locator path chaining
    # Methods with @Path (resource_path concept) and a return_type that matches
    # a class with resource_path or route methods are subresource locators.
    # Propagate the accumulated path prefix to the target class's route methods.
    _apply_subresource_locator_paths(symbols, class_lookup)

    # Phase 3: Usage-based matching (v1.1.x)
    if usage_contexts:
        for ctx in usage_contexts:
            # Distinct from the `for symbol in symbols:` loop var above (that is
            # a Symbol; this is a nullable lookup result), so mypy does not
            # report [no-redef]/[assignment] (WI-hokag).
            resolved_symbol: Symbol | None = None

            # Try direct symbol_ref lookup first
            if ctx.symbol_ref:
                resolved_symbol = symbol_by_id.get(ctx.symbol_ref)

            # Fallback: try name-based resolution from metadata (INV-002)
            # This handles cases where view_name exists but symbol_ref wasn't set
            # because the symbol was in a different file during analysis
            if resolved_symbol is None and ctx.metadata:
                view_name = ctx.metadata.get("view_name")
                if view_name:
                    resolved_symbol = fallback_names.lookup(view_name, ctx.path)

            if not resolved_symbol:
                continue

            # Match against usage patterns, of the context's own language.
            ctx_language = gate.file_language(ctx.path)
            matches = [
                m for m in match_usage_patterns(
                    ctx, pattern_defs, fallback_names.host_languages(ctx.path),
                )
                if gate.admits(m, ctx.path, ctx_language, ctx.context_name)
            ]
            if matches:
                if resolved_symbol.meta is None:
                    resolved_symbol.meta = {}

                # Append to existing concepts, deduplicating.
                # Both definition-based (Phase 1) and usage-based (Phase 3)
                # can produce the same concept (e.g., Go route handlers
                # matched by both decorator and UsageContext patterns).
                # Both phases route through the single fold on the key's
                # merge_union declaration (write_meta_key) (INV-hazov).
                write_meta_key(resolved_symbol.meta, "concepts", matches)

    if report is not None:
        _report_new_concepts(symbols, before, pattern_defs, report)
    return symbols


@dataclass
class DeferredResolutionStats:
    """Statistics from deferred symbol resolution phase.

    Tracks how many UsageContexts were resolved and by which strategy,
    enabling observability into the resolution process. Three counters are
    picks among several same-named candidates: ``resolved_path_hint`` (the
    module the reference names selects one), ``resolved_ambiguous`` (exactly
    one is defined in the usage context's own file, ``caller_file``) and
    ``resolved_by_position`` (several candidates hold the reference's exact
    name and nothing the reference says tells them apart: the first in
    source order is taken). A tie among SUFFIX matches with no evidence is
    left unresolved by the resolver (WI-jomik) and counts in
    ``still_unresolved``.
    """

    total_unresolved: int = 0
    resolved_exact: int = 0
    resolved_suffix: int = 0
    resolved_path_hint: int = 0
    resolved_ambiguous: int = 0
    resolved_by_position: int = 0
    still_unresolved: int = 0

    @property
    def total_resolved(self) -> int:
        """Total number of successfully resolved UsageContexts."""
        return (
            self.resolved_exact
            + self.resolved_suffix
            + self.resolved_path_hint
            + self.resolved_ambiguous
            + self.resolved_by_position
        )


_MODULE_SEPARATORS = re.compile(r"[./\\:]+")


def _module_match_depth(path: str, module_parts: list[str]) -> int:
    """How strongly the file ``path`` is the module a reference names.

    The file's own module path (its path without the extension) and its
    package's (its directory) are each compared with ``module_parts`` from
    the end. They match when one is a whole suffix of the other: the
    reference is shorter (``views`` or ``app.views`` for
    ``backend/app/views.py``), or the file's path is, because the analysed
    root sits below the import root (``pretix.control.views.organizer`` for
    ``control/views/organizer.py``). The result is the number of components
    matched, 0 for no match: ``django.contrib.auth.views`` is not
    ``app/views.py``, whose ``app`` is not ``auth``.
    """
    components = [c for c in path.split("/") if c]
    if not components or not module_parts:
        return 0
    package = components[:-1]
    module = [*package, components[-1].rsplit(".", 1)[0]]
    best = 0
    for own in (module, package):
        shared = min(len(own), len(module_parts))
        if shared and own[-shared:] == module_parts[-shared:]:
            best = max(best, shared)
    return best


def _pick_among_tied(
    holders: tuple[Symbol, ...], module_hint: str | None, caller_path: str,
) -> tuple[Symbol, str]:
    """The one of several holders of a reference's exact name, and why.

    ``holders`` are in source order. What the reference itself says is asked
    first, in this order: a reference in production code does not name test
    code while a production holder exists; the module it names (``views`` of
    ``views.list_users``, or the ``module_name`` an analyzer recorded from
    the reference's import) selects the one holder whose file matches it
    most deeply (``_module_match_depth``); exactly one holder is declared in
    the reference's own file. With none of that the first in source order is
    taken and the pick is reported as ``position``, so it is the same in
    every run and is counted as a pick rather than as a match.

    A module that matches NO holder is not used as evidence against them:
    the pick still falls to the reference's file, then to position.
    """
    from .paths import is_test_node
    from .selection.filters import is_test_path

    candidates = list(holders)
    if not is_test_path(caller_path):
        production = [c for c in candidates if not is_test_node(c.path, c.meta)]
        if production:
            candidates = production
    if len(candidates) == 1:
        return candidates[0], "exact"
    if module_hint:
        module_parts = [p for p in _MODULE_SEPARATORS.split(module_hint) if p]
        depths = [_module_match_depth(c.path, module_parts) for c in candidates]
        deepest = max(depths)
        if deepest and depths.count(deepest) == 1:
            return candidates[depths.index(deepest)], "path_hint"
    own = [c for c in candidates if c.path == caller_path]
    if len(own) == 1:
        return own[0], "caller_file"
    return candidates[0], "position"


def resolve_deferred_symbol_refs(
    symbols: list["Symbol"],
    usage_contexts: list[UsageContext],
) -> DeferredResolutionStats:
    """Resolve symbol_ref for UsageContexts that couldn't be resolved during analysis.

    Usage patterns extracted by analyzers become concepts on nodes only once
    their string-based handler references are resolved to actual Symbol IDs
    (INV-002).

    The problem: When an analyzer extracts a UsageContext (e.g., Django URL pattern
    referencing 'views.list_users'), the target symbol may be in a different file
    that hasn't been analyzed yet, so symbol_ref is None.

    The solution: After ALL analyzers have run, we have a complete symbol table.
    This function uses that table to resolve deferred references using multiple
    strategies:

    1. Exact match: view_name matches a symbol's name exactly
    2. Suffix match: view_name "list_users" matches "myapp.views.list_users"
    3. Path hint: When ambiguous, prefer symbols in paths matching module hints

    Which symbols a reference can name, and which of two holders of one key
    the table keeps, is ``reference_candidates``' rule: the symbols of the
    context's host languages (a Python ``urls.py`` does not name a JavaScript
    class), a ``qualified_name`` before a ``name``, source order among equals.
    Several holders of the reference's exact name are told apart by
    ``_pick_among_tied``. (It was one table over every symbol of every
    language, last write wins, in ``symbols`` order, which named a different
    symbol from run to run: WI-talug.)

    Args:
        symbols: All symbols from all analyzers (complete symbol table)
        usage_contexts: All UsageContexts, some with symbol_ref=None

    Returns:
        DeferredResolutionStats with resolution metrics

    Side Effects:
        Mutates UsageContext objects: sets symbol_ref when resolved
    """
    from .symbol_resolution import NameResolver

    stats = DeferredResolutionStats()

    # Build lookup indices
    symbol_by_id: dict[str, "Symbol"] = {s.id: s for s in symbols}
    pool = CandidatePool(symbols)
    # Per candidate language set: the two-tier name table, and a NameResolver
    # over it for suffix matching.
    tables: dict[frozenset[str] | None, tuple[NameTiers, NameResolver]] = {}

    # Process UsageContexts with unresolved symbol_ref
    for ctx in usage_contexts:
        # Skip if already resolved
        if ctx.symbol_ref and ctx.symbol_ref in symbol_by_id:
            continue

        # This one needs resolution
        stats.total_unresolved += 1

        # Extract resolution hints from metadata
        # Different analyzers use different keys, so we check multiple
        resolution_hints = _extract_resolution_hints(ctx)

        if not resolution_hints["name"]:
            stats.still_unresolved += 1
            continue

        # Build path hint from module info if available
        path_hint = resolution_hints.get("module_path")

        languages = pool.host_languages(ctx.path)
        table = tables.get(languages)
        if table is None:
            tiers = two_tier_name_table(pool.candidates(languages))
            table = tables[languages] = (tiers, NameResolver(tiers.symbol_by_name))
        tiers, resolver = table

        # Several holders of the exact name: ask the reference which.
        tied = tiers.tied.get(resolution_hints["name"])
        if tied is not None:
            picked, how = _pick_among_tied(tied, path_hint, ctx.path)
            ctx.symbol_ref = picked.id
            if how == "exact":
                stats.resolved_exact += 1
            elif how == "path_hint":
                stats.resolved_path_hint += 1
            elif how == "caller_file":
                stats.resolved_ambiguous += 1
            else:
                stats.resolved_by_position += 1
            continue

        # Attempt resolution
        result = resolver.lookup(
            resolution_hints["name"],
            allow_suffix=True,
            path_hint=path_hint,
            caller_path=ctx.path,
        )

        if result.found:
            # result.found implies a resolved symbol.
            assert result.symbol is not None
            # Update the UsageContext with resolved symbol_ref
            ctx.symbol_ref = result.symbol.id

            # Track which strategy worked
            match_type = result.match_type or "exact"
            if match_type == "exact" or result.confidence >= 1.0:
                stats.resolved_exact += 1
            elif match_type == "path_hint":
                stats.resolved_path_hint += 1
            elif match_type == "caller_file":
                stats.resolved_ambiguous += 1
            else:
                stats.resolved_suffix += 1
        else:
            stats.still_unresolved += 1

    return stats


def _extract_resolution_hints(ctx: UsageContext) -> dict[str, str | None]:
    """Extract resolution hints from UsageContext metadata.

    Different analyzers store handler names in different metadata keys.
    This function normalizes the extraction.

    Returns:
        Dict with 'name' (required for resolution) and optional hints:
        - name: The symbol name to resolve (e.g., "list_users")
        - module_path: Path hint for disambiguation (e.g., "views")
        - qualified_name: Full qualified name if available
    """
    hints: dict[str, str | None] = {
        "name": None,
        "module_path": None,
        "qualified_name": None,
    }

    if not ctx.metadata:
        return hints

    # Priority order for name extraction:
    # 1. view_name (Django, Rails)
    # 2. handler (Express, Fastify)
    # 3. handler_name (generic)
    # 4. callback (event-based)
    # 5. function_name (generic)
    name_keys = ["view_name", "handler", "handler_name", "callback", "function_name"]
    for key in name_keys:
        if ctx.metadata.get(key):
            raw_name = ctx.metadata[key]
            # Handle dotted names like "views.list_users"
            if "." in raw_name:
                parts = raw_name.rsplit(".", 1)
                hints["module_path"] = parts[0]
                hints["name"] = parts[1]
                hints["qualified_name"] = raw_name
            else:
                hints["name"] = raw_name
            break

    # Additional path hint from module_name if name doesn't have dots
    if hints["name"] and not hints["module_path"]:
        module_hint = ctx.metadata.get("module_name") or ctx.metadata.get("module")
        if module_hint:
            hints["module_path"] = module_hint

    return hints


def _materialized_route_meta(handler: Symbol) -> dict[str, Any]:
    """The meta a route marker materialized from ``handler`` adds: the
    handler it came from, and the route's transport when the handler
    records one (``route_protocol``: a fastify ``{ websocket: true }``
    route, WI-rikum part 1), so ``routes.route_of`` reads it off the
    marker. The method, the marker's name and its stable id stay the
    verb's."""
    meta: dict[str, Any] = {"materialized_from": handler.id}
    protocol = (handler.meta or {}).get("route_protocol")
    if protocol:
        meta["route_protocol"] = protocol
    return meta


def materialize_route_symbols(
    symbols: list[Symbol], origin_run_id: str = ""
) -> list[Symbol]:
    """Create route-marker symbols (kind='function') for enriched handlers.

    After ``enrich_symbols()`` tags handler methods with ``concept: route``,
    this function creates corresponding route IR nodes that the
    ``route_handler`` linker can use to produce ``dispatches_to`` edges.

    This is needed for annotation-based frameworks (JAX-RS, Spring MVC,
    ASP.NET) where route info is distributed across class/method annotations
    rather than centralized in a routing DSL.  Language analyzers for Go
    and JS/TS already create route symbols directly; this function fills the
    gap for frameworks that rely on YAML pattern enrichment.

    Args:
        symbols: All symbols (already enriched by ``enrich_symbols``).
        origin_run_id: execution_id of the ``route-materializer`` AnalysisRun
            the caller minted for this pass. Stamped onto every emitted marker
            so its node->AnalysisRun provenance join is intact (WI-tufil /
            WI-mosil). Defaults to "" for unit callers that don't validate.

    Returns:
        List of new route Symbol objects to extend the symbol list.
        Does NOT modify the input list.
    """
    from .analyze.base import make_route_symbol
    from .ir import Span, Symbol as SymbolCls, make_pass_id

    pass_id = make_pass_id("route-materializer")
    new_route_symbols: list[SymbolCls] = []
    seen_routes: set[str] = set()  # Dedupe by (method, path)

    # Also dedupe against analyzer-emitted route-marker symbols (WI-tizad).
    # Django's urls.py analyzer creates routes at the URL registration site
    # (e.g. `path("/users/", UsersView.as_view())`) AND the view class's
    # get/post methods get concept=route via framework enrichment. Without
    # this pre-populate, the same (method, path) pair is emitted twice:
    # once at urls.py and once at the view method.
    for existing in symbols:
        if (existing.meta or {}).get("framework_role") != "route":
            continue
        em = existing.meta or {}
        ex_method = str(em.get("http_method") or "").upper()
        ex_path = em.get("route_path") or ""
        if ex_method and ex_method != "ANY":
            seen_routes.add(f"{ex_method}:{ex_path}")

    for sym in symbols:
        if not sym.meta:
            continue
        concepts = sym.meta.get("concepts", [])
        if not concepts:
            continue

        for concept in concepts:
            if not isinstance(concept, dict):  # pragma: no cover
                continue
            if concept.get("concept") != "route":
                continue

            # Already has a route symbol (e.g., Go/JS analyzers created one)
            if (sym.meta or {}).get("framework_role") == "route":
                continue

            method_raw = (concept.get("method") or "").upper()
            path = concept.get("path") or ""

            # Stapler convention: doXxx → POST /xxx, getXxx → GET /xxx
            # When the YAML pattern matches method_name but doesn't set
            # extract_method, we can derive method + path from the name.
            if not method_raw and sym.name:
                short_name = sym.name.split(".")[-1]
                if short_name.startswith("do") and len(short_name) > 2 and short_name[2].isupper():
                    method_raw = "POST"
                    path = "/" + short_name[2].lower() + short_name[3:]
                elif short_name.startswith("get") and len(short_name) > 3 and short_name[3].isupper():
                    method_raw = "GET"
                    path = "/" + short_name[3].lower() + short_name[4:]

            # Need at least a method to create a meaningful route node
            if not method_raw:
                continue

            # Comma-joined method lists (e.g., Starlette ``Route('/x', h,
            # methods=['GET', 'POST'])`` flowed through
            # ``_extract_from_metadata`` which comma-joins list values)
            # must be expanded into one route Symbol per method. The
            # analyzer-side starlette extractor already iterates per
            # method; without this split, the YAML+materialize path
            # would emit a single ``GET,POST`` route Symbol that the
            # WI-tizad dedupe (keyed on the joined string) misses,
            # producing a duplicate alongside the per-method analyzer
            # emissions. starlette.yaml can load without an explicit
            # manifest declaration (bare-name framework promotion via a
            # ``starlette.routing`` import, WI-pusad), so both paths can
            # fire on one repo.
            if "," in method_raw:
                methods_list = [m.strip() for m in method_raw.split(",") if m.strip()]
            else:
                methods_list = [method_raw]

            for method in methods_list:
                # Dedupe: same (method, path) pair already materialized.
                #
                # WI-misud: when the source symbol is kind="file", scope the
                # dedupe key by source symbol id. File-level route concepts
                # (WI-tisam: node-http.yaml's startStandaloneServer
                # / http.createServer catch-all patterns) attach to file Symbols
                # via UC-enrichment, and different files calling these framework
                # entry points are DISTINCT deployments — not duplicate
                # registrations of the same handler. The Django-style cross-file
                # dedupe (urls.py + views.py declaring the same route) still
                # applies for kind="method" / kind="function" sources.
                if sym.kind == "file":
                    route_key = f"{method}:{path}:{sym.id}"
                else:
                    route_key = f"{method}:{path}"
                if route_key in seen_routes:
                    continue
                seen_routes.add(route_key)

                # Anchored at the handler's span. WI-hafap: Symbol.span is Optional,
                # and a span-less handler anchors at the degenerate zero span (the
                # line-0 fallback convention). Minted through the shared chokepoint,
                # so the marker is the same ADR-0031 Class-B stand-in every analyzer
                # emits (WI-mupal) and its id round-trips (WI-tufil).
                handler_span = sym.span if sym.span is not None else Span(
                    start_line=0, end_line=0, start_col=0, end_col=0,
                )
                new_route_symbols.append(make_route_symbol(
                    language=sym.host_language or "unknown",
                    path=sym.path,
                    span=Span(
                        start_line=handler_span.start_line,
                        end_line=handler_span.end_line,
                        start_col=handler_span.start_col,
                        end_col=handler_span.end_col,
                    ),
                    method=method,
                    route_path=path,
                    origin=pass_id,
                    origin_run_id=origin_run_id,
                    handler_ref=sym.name,
                    extra_meta=_materialized_route_meta(sym),
                ))

    return new_route_symbols


_HTTP_METHOD_NAMES: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
)


def expand_class_based_view_routes(
    symbols: "list[Symbol]", origin_run_id: str = "",
) -> "tuple[list[Symbol], set[str]]":
    """Expand CBV routes into one route per declared HTTP method.

    WI-lojoh: when a Django ``re_path``/``path``/``url`` registers a view via
    ``Cls.as_view()``, the analyzer emits a single route marker (``meta.framework_role='route'``)
    with ``http_method='ANY'`` and ``meta.view_name`` set to the class name.
    This pass looks up the view class's child methods (named ``get``, ``post``,
    ``put``, ``patch``, ``delete``, ``head``, ``options``, ``trace``) by
    walking the global symbol list and emits one new route per declared
    method. The original "ANY" route is dropped only when expansion succeeds
    — otherwise it stays as-is so unresolved cross-file CBVs (e.g. views
    imported from a third-party Django app) still surface in ``routes``
    output, just labeled ``[ANY]`` instead of falsely labeled ``[GET]``.

    A marker whose analyzer resolved the view class (``meta.handler_ref``, a
    symbol id) hands that id to each per-method marker, so the route-handler
    linker binds them to the class the registration names.

    The METHOD lookup is name-only (no module qualification): if two unrelated
    classes share a name like ``LoginView``, their methods are unioned. This
    is conservative — better to over-report HTTP methods than to miss real
    handlers — and matches how Django itself dispatches in practice (the
    URLconf binds whichever class is in scope at registration time).

    Args:
        symbols: All symbols in the behavior map (read-only).

    Returns:
        A tuple ``(new_routes, removed_route_ids)``:
        - ``new_routes`` is the list of newly minted per-method route
          symbols to extend the symbol list with.
        - ``removed_route_ids`` is the set of original "ANY" route IDs that
          should be dropped (only populated when expansion succeeded for
          that route).
    """
    from .analyze.base import make_route_symbol
    from .ir import Span, make_pass_id

    # Build view_class_name -> set of declared HTTP method names.
    # Method symbols are named "ClassName.method"; a class can define a
    # subset like {"get", "post"}.
    cls_methods: dict[str, set[str]] = {}
    for sym in symbols:
        if sym.kind != "method" or not sym.name:
            continue
        if "." not in sym.name:
            continue
        cls_name, _, method_name = sym.name.rpartition(".")
        if method_name in _HTTP_METHOD_NAMES:
            cls_methods.setdefault(cls_name, set()).add(method_name)

    pass_id = make_pass_id("django-cbv-method-expander")
    new_routes: "list[Symbol]" = []
    removed_ids: set[str] = set()

    for sym in symbols:
        if not sym.meta or sym.meta.get("framework_role") != "route":
            continue
        meta = sym.meta
        # Only expand routes flagged as class-based with method=ANY.
        if not meta.get("is_class_based_view"):
            continue
        if (meta.get("http_method") or "").upper() != "ANY":
            continue
        view_name = meta.get("view_name")
        if not view_name:
            continue
        methods = cls_methods.get(view_name)
        if not methods:
            # Cross-file CBV (e.g., django.contrib.auth.views.LoginView)
            # whose class definition isn't in the analyzed repo. Leave the
            # ANY route in place — honest "we don't know" beats a fabricated
            # "GET" default.
            continue

        route_path = meta.get("route_path") or "/"
        # WI-hafap: Symbol.span is Optional. A span-less ANY route anchors
        # its per-method expansions at the degenerate zero span (line-0
        # fallback convention); make_route_symbol requires a concrete Span.
        src_span = sym.span if sym.span is not None else Span(
            start_line=0, end_line=0, start_col=0, end_col=0,
        )
        for method_name in sorted(methods):
            http_method = method_name.upper()
            # Minted through the shared chokepoint, which derives the name from
            # method+path, rather than by concatenating onto the parent
            # marker's name: a parent name containing a separator such as ``:``
            # would land in make_symbol_id's name slot and produce an id that
            # cannot be parsed back into its ADR-0036 slots
            # (WI-javag / WI-zugob).
            new_routes.append(make_route_symbol(
                language=sym.host_language or "python",
                path=sym.path,
                span=Span(
                    start_line=src_span.start_line,
                    end_line=src_span.end_line,
                    start_col=src_span.start_col,
                    end_col=src_span.end_col,
                ),
                method=http_method,
                route_path=route_path,
                origin=pass_id,
                origin_run_id=origin_run_id,
                # The view class the analyzer resolved for the registration,
                # when it did: the per-method markers stand for the same
                # route and are served by the same class.
                handler_ref=meta.get("handler_ref"),
                extra_meta={
                    "view_name": view_name,
                    "view_method": method_name,
                    "expanded_from": sym.id,
                },
            ))
        removed_ids.add(sym.id)

    return new_routes, removed_ids


def clear_pattern_cache() -> None:
    """Clear the pattern cache. For testing only."""
    _PATTERN_CACHE.clear()
    _DECLARED_IDS.clear()
    _CHANNEL_IDS.clear()
    _call_usage_rows.cache_clear()
    _names_call.cache_clear()
