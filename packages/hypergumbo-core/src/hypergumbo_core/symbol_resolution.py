# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified symbol resolution with pluggable matching strategies.

This module provides a shared framework for cross-file symbol resolution
across all language analyzers. It supports three registry formats used by
different language analyzers:

Registry Formats
----------------
1. **SymbolResolver**: For `dict[tuple[str, str], Symbol]` (Python)
   - Keys are (module_name, symbol_name) tuples
   - Suffix matching on module names: finds `backend.app.crud` for `app.crud`

2. **NameResolver**: For `dict[str, Symbol]` (most analyzers, e.g. JS/TS, Java, Rust)
   - Keys are simple or qualified names ("foo" or "MyClass.foo")
   - Suffix matching on names: finds `MyClass.doWork` for `doWork`
   - The analyzer base class hands it a :class:`HolderRegistry`, a dict
     that also keeps every symbol written under a name (``holders``); a name
     two declarations hold is then a tie the lookup can see, where a plain
     dict kept the one written last and the lookup returned it at 1.0
     (WI-gizon). A plain dict still works and is read as one holder per key.

3. **ListNameResolver**: For `dict[str, list[Symbol]]` (e.g. Go, Java, C#, PHP)
   - Keys are names, values are lists (multiple symbols can share a name)
   - Disambiguates using path hints from import statements

Problem Example
---------------
A Python file at `backend/app/crud.py` is registered with module name
`backend.app.crud`, but imports say `from app.crud import X`. The exact
lookup `(app.crud, X)` fails, but suffix matching finds `(backend.app.crud, X)`.

Similarly, in Java, a method `doWork` might be registered as `MyClass.doWork`,
but a call site only knows `doWork`. Suffix matching resolves this.

Usage
-----
```python
from hypergumbo_core.symbol_resolution import SymbolResolver, NameResolver, ListNameResolver

# Python: (module, name) keyed registry
resolver = SymbolResolver(global_symbols)
result = resolver.lookup("app.crud", "create_item")

# JS/Java/etc: name-keyed registry
resolver = NameResolver(global_symbols)
result = resolver.lookup("doWork")  # Finds "MyClass.doWork"

# Go: list-valued registry with disambiguation
resolver = ListNameResolver(global_symbols)
result = resolver.lookup("Register", path_hint="grpc")
```

For a single lookup, ``lookup_symbol`` and ``lookup_name`` wrap the first two.

Design Rationale
----------------
- **Lazy indexing**: Suffix index is built on first fuzzy lookup, not upfront.
  SymbolResolver's indexes live in a small per-registry LRU cache
  (``_INDEX_CACHE``), so every resolver over the same registry shares one
  index instead of rebuilding it; ``clear_registry_index_cache`` resets it
  (tests, or a registry mutated without changing its length).
- **Confidence tracking**: Fuzzy matches return lower confidence multipliers.
  Where a pick among N candidates is still made (a ``variants`` registry,
  ``SymbolResolver``'s ``allow_ambiguous``) it scales as 1/sqrt(N), so a name
  defined on dozens of types scores far below a two-way tie.
- **Disambiguation**: NameResolver prefers non-test candidates when
  ``caller_path`` is a non-test file. ListNameResolver matches path hints on
  whole trailing directory components (an import of ``.../api`` matches files
  directly in ``api/``, not in ``api/v2/client/``), can return unresolved
  instead of guessing once a name reaches ``ambiguity_threshold`` candidates.
- **No guessing among candidates** (WI-jomik): a lookup that would have to
  PICK among two or more candidates (``ambiguous`` / ``suffix_ambiguous``) is
  unresolved -- symbol ``None``, candidates kept -- unless exactly one
  candidate is defined in the caller's own file (``caller_path``, or the file
  the base class set in ``NameResolver.current_file``), which is returned as
  ``match_type="caller_file"``. A path hint that matches exactly one
  candidate is evidence (``path_hint``); one that matches several narrows the
  set and picks none (WI-rovol). With ``soft_hint`` a LONE candidate outside
  the hint is still returned (see ``ListNameResolver.lookup``). An analyzer
  that gets such a tie back emits the call as an unresolved edge
  (``analyze.base.refused_tie``) rather than dropping it. Without in-file or
  import evidence such a pick binds the wrong target far more often than the
  right one, and sharing the caller's directory is not evidence enough. A
  guess among candidates reads, to every consumer, as a real in-repo call, so
  the resolver leaves it unresolved for the analyzer's unresolved path rather
  than grading it lower (ADR-0039 ruling 6 grades a resolution; it does not
  license a guess).
- **Strategy composition**: Multiple strategies can be combined per lookup
- **Language agnostic**: Core logic works for any language; strategies adapt
"""

from __future__ import annotations

import math
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Final

from . import kept_work, resolved_by
from .paths import is_test_node
from .selection.filters import is_test_path

if TYPE_CHECKING:
    from .ir import Symbol

    _SymbolDict = dict[str, Symbol]
else:
    _SymbolDict = dict


#: ``LookupResult.match_type``: how a lookup found its symbol, or why it did
#: not. The first five are returned WITH a symbol, the last two without one
#: (unless a ``variants`` registry or ``allow_ambiguous`` makes the pick).
MATCH_EXACT: Final = "exact"  # the key was found verbatim; says nothing about what scoped it
MATCH_PATH_HINT: Final = "path_hint"  # the caller's path hint (an import, as a rule) chose among candidates
MATCH_CALLER_FILE: Final = "caller_file"  # the one candidate defined in the caller's own file
MATCH_SUFFIX: Final = "suffix"  # the one key ending in the name
MATCH_SOFT_HINT_FALLBACK: Final = "soft_hint_fallback"  # a lone candidate outside the hint
MATCH_AMBIGUOUS: Final = "ambiguous"  # two or more candidates for the key
MATCH_SUFFIX_AMBIGUOUS: Final = "suffix_ambiguous"  # two or more keys ending in the name

#: What each match type says scoped the choice (``Edge.resolved_by``,
#: :mod:`hypergumbo_core.resolved_by`). A path hint is read as an import, which
#: is what analyzers pass; a caller that passes something else as the hint (a
#: resolved type, a directory) states its own value instead of this one.
_RESOLVED_BY_OF_MATCH: Final[dict[str, str]] = {
    MATCH_PATH_HINT: resolved_by.IMPORT,
    MATCH_CALLER_FILE: resolved_by.SAME_FILE,
}


@dataclass
class LookupResult:
    """Result of a symbol lookup operation.

    Attributes:
        symbol: The resolved symbol, or None if not found.
        confidence: Confidence multiplier (1.0 for exact, lower for fuzzy).
        match_type: How the symbol was matched ("exact", "suffix",
            "path_hint", "caller_file", "soft_hint_fallback"), or why it was
            not ("ambiguous", "suffix_ambiguous").
        candidates: The candidates found, where the strategy records them
            (an exact-key hit records none); an ambiguous lookup keeps all.
    """

    symbol: Symbol | None
    confidence: float = 1.0
    match_type: str = MATCH_EXACT
    candidates: list[Symbol] = field(default_factory=list)

    @property
    def found(self) -> bool:
        """Whether a symbol was found."""
        return self.symbol is not None

    @property
    def is_ambiguous(self) -> bool:
        """Whether multiple candidates were found."""
        return len(self.candidates) > 1

    @property
    def resolved_by(self) -> str:
        """What scoped this lookup's choice, as a ``resolved_by`` value.

        ``import`` for a path-hint match, ``same_file`` for the caller-file
        pick, ``name`` for everything else: an exact key, a unique suffix and
        a graded pick among candidates all found the symbol by its name among
        every declaration the registry holds.
        """
        return _RESOLVED_BY_OF_MATCH.get(self.match_type, resolved_by.NAME)


def _caller_file_pick(
    candidates: list[Symbol], caller_path: str | None,
) -> Symbol | None:
    """The one candidate defined in the caller's own file, else None.

    The in-file evidence a non-unique pick needs (see the module docstring):
    two candidates in the caller's file are still a guess.
    """
    if not caller_path:
        return None
    own = [c for c in candidates if c.path == caller_path]
    return own[0] if len(own) == 1 else None


def _choose_among(
    candidates: list[Symbol], hints: list[str] | None, own_paths: set[str],
    unresolved_match: str, hint_confidence: float, *,
    narrowed: list[Symbol] | None = None,
) -> LookupResult:
    """The one of several candidates the evidence names, else no symbol.

    Evidence in a fixed order: an import hint (a path substring) that matches
    exactly one candidate; then exactly one candidate in the caller's own file
    (any of ``own_paths``), among those the hints left. Anything else is a
    guess and is unresolved, with every candidate kept (ADR-0064).
    """
    pool = narrowed or candidates
    if hints:
        matched = [c for c in candidates if any(h in c.path for h in hints)]
        if len(matched) == 1:
            return LookupResult(symbol=matched[0], confidence=hint_confidence,
                                match_type=MATCH_PATH_HINT, candidates=candidates)
        pool = matched or pool
    own = [c for c in pool if c.path in own_paths]
    if len(own) == 1:
        return LookupResult(symbol=own[0], confidence=hint_confidence,
                            match_type=MATCH_CALLER_FILE, candidates=candidates)
    return LookupResult(symbol=None, match_type=unresolved_match, candidates=candidates)


#: How many registries keep a cached index. One registry per analysis run is
#: the norm, so this only needs to cover a handful of concurrent analyses; the
#: cache holds a STRONG reference to each registry (see ``_registry_indexes``),
#: so an unbounded cache would pin every registry a long-lived process ever saw.
_INDEX_CACHE_MAX = 4


@dataclass
class _RegistryIndexes:
    """The lazily-built indexes for ONE registry, shared across resolvers.

    ``registry`` is a STRONG reference and that is load-bearing, not an
    oversight: the cache is keyed on ``id(registry)``, and a plain ``dict``
    cannot be weakly referenced. Holding the registry alive is what stops its
    id being recycled onto a different object and served a foreign index. The
    cost is bounded by :data:`_INDEX_CACHE_MAX`.

    ``size`` is the registry's length when the indexes were built. It is the
    staleness check, and it is ``len()`` — O(1) — deliberately: the whole point
    of the cache is to stop per-lookup work proportional to the registry, so a
    validity check that walks the keys would reintroduce the very cost being
    removed (an O(R) check over L lookups is still O(L*R)).
    """

    registry: dict[tuple[str, str], Symbol]
    size: int
    suffix: dict[str, list[tuple[str, str]]] | None = None
    name: dict[str, list[tuple[str, str]]] | None = None
    top_levels: frozenset[str] | None = None


_INDEX_CACHE: "OrderedDict[int, _RegistryIndexes]" = OrderedDict()


def _registry_indexes(
    registry: dict[tuple[str, str], Symbol],
) -> _RegistryIndexes:
    """The index holder for *registry*, creating and LRU-evicting as needed.

    Returns a fresh holder when the registry is unseen, when its id belongs to a
    different object, or when its length has changed since the indexes were
    built — so a grown or shrunk registry is reindexed rather than answered
    from a stale index.
    """
    key = id(registry)
    kept_work.used(_registry_indexes, key)
    entry = _INDEX_CACHE.get(key)
    if (
        entry is not None
        and entry.registry is registry
        and entry.size == len(registry)
    ):
        _INDEX_CACHE.move_to_end(key)
        return entry
    with kept_work.filling(_registry_indexes, key):
        entry = _RegistryIndexes(registry=registry, size=len(registry))
        _INDEX_CACHE[key] = entry
        _INDEX_CACHE.move_to_end(key)
        while len(_INDEX_CACHE) > _INDEX_CACHE_MAX:
            _INDEX_CACHE.popitem(last=False)
    return entry


def clear_registry_index_cache() -> None:
    """Drop every cached registry index.

    For tests, and for a caller that has mutated a registry in a way ``len()``
    cannot see (adding one key while removing another). Ordinary code does not
    need it — nothing in this repository mutates a registry after building a
    resolver over it.
    """
    _INDEX_CACHE.clear()


class SymbolResolver:
    """Unified symbol resolution with lazy indexing and pluggable strategies.

    This class wraps a symbol registry (dict mapping (module, name) -> Symbol)
    and provides flexible lookup with fallback strategies for handling module
    name mismatches.

    The resolver builds indexes lazily on first use to avoid overhead when
    exact matches suffice (the common case).

    Attributes:
        registry: The underlying symbol registry.
    """

    # Confidence multipliers for different match types
    CONFIDENCE_EXACT = 1.0
    CONFIDENCE_SUFFIX = 0.85
    CONFIDENCE_PATH_HINT = 0.90
    CONFIDENCE_AMBIGUOUS = 0.70

    def __init__(self, registry: dict[tuple[str, str], Symbol]) -> None:
        """Initialize resolver with a symbol registry.

        Args:
            registry: Dict mapping (module_name, symbol_name) -> Symbol.
                      This is the standard format used by language analyzers.
        """
        self.registry = registry
        self._suffix_index: dict[str, list[tuple[str, str]]] | None = None
        self._name_index: dict[str, list[tuple[str, str]]] | None = None
        self._top_level_index: frozenset[str] | None = None

    def lookup(
        self,
        module: str,
        name: str,
        *,
        path_hints: dict[str, str] | None = None,
        allow_suffix: bool = True,
        allow_ambiguous: bool = False,
    ) -> LookupResult:
        """Look up a symbol with fallback strategies.

        Tries strategies in order:
        1. Exact match on (module, name)
        2. Path hint matching (if path_hints provided)
        3. Suffix matching (if allow_suffix=True)

        Args:
            module: The module name from the import statement.
            name: The symbol name being looked up.
            path_hints: Optional dict mapping aliases to full paths (Go-style).
            allow_suffix: Whether to try suffix matching as fallback.
            allow_ambiguous: If True, return first match even if ambiguous.

        Returns:
            LookupResult with the found symbol and match metadata.
        """
        # Strategy 1: Exact match (O(1), always tried first)
        exact = self.registry.get((module, name))
        if exact is not None:
            return LookupResult(symbol=exact, confidence=self.CONFIDENCE_EXACT)

        # Strategy 2: Path hint matching (Go-style)
        if path_hints is not None:
            result = self._lookup_with_path_hints(module, name, path_hints)
            if result.found:
                return result

        # Strategy 3: Suffix matching
        if allow_suffix:
            result = self._lookup_suffix(module, name, allow_ambiguous)
            if result.found or result.candidates:
                return result

        # Not found
        return LookupResult(symbol=None)

    def lookup_by_name(
        self,
        name: str,
        *,
        path_hint: str | None = None,
    ) -> LookupResult:
        """Look up a symbol by name only, with optional path hint for disambiguation.

        Useful when the module is unknown but we have a path hint (like Go's
        import path) to help disambiguate among multiple candidates.

        Args:
            name: The symbol name to look up.
            path_hint: Optional path substring to prefer in candidates.

        Returns:
            LookupResult, potentially with multiple candidates if ambiguous.
        """
        self._ensure_name_index()
        assert self._name_index is not None

        candidates_keys = self._name_index.get(name, [])
        if not candidates_keys:
            return LookupResult(symbol=None)

        candidates = [self.registry[key] for key in candidates_keys]

        if len(candidates) == 1:
            return LookupResult(
                symbol=candidates[0],
                confidence=self.CONFIDENCE_EXACT,
                candidates=candidates,
            )

        # Multiple candidates - try to disambiguate with path hint
        if path_hint:
            for candidate in candidates:
                if path_hint in candidate.path:
                    return LookupResult(
                        symbol=candidate,
                        confidence=self.CONFIDENCE_PATH_HINT,
                        match_type=MATCH_PATH_HINT,
                        candidates=candidates,
                    )

        # Ambiguous: no guess among candidates (module docstring).
        return LookupResult(
            symbol=None,
            match_type=MATCH_AMBIGUOUS,
            candidates=candidates,
        )

    def _lookup_suffix(
        self, module: str, name: str, allow_ambiguous: bool
    ) -> LookupResult:
        """Look up symbol using suffix matching.

        Finds any (mod, name) where mod ends with '.{module}'.
        For example, looking for 'app.crud' matches 'backend.app.crud'.

        Args:
            module: The module suffix to match.
            name: The symbol name.
            allow_ambiguous: Whether to return a result if multiple match.

        Returns:
            LookupResult with suffix match or None.
        """
        self._ensure_suffix_index()
        assert self._suffix_index is not None

        # Look up all (module, name) pairs where module ends with this suffix
        candidates_keys = self._suffix_index.get(module, [])
        matching = [key for key in candidates_keys if key[1] == name]

        if not matching:
            return LookupResult(symbol=None)

        if len(matching) == 1:
            symbol = self.registry[matching[0]]
            return LookupResult(
                symbol=symbol,
                confidence=self.CONFIDENCE_SUFFIX,
                match_type=MATCH_SUFFIX,
                candidates=[symbol],
            )

        # Multiple matches - ambiguous
        candidates = [self.registry[key] for key in matching]
        if allow_ambiguous:
            return LookupResult(
                symbol=candidates[0],
                confidence=self.CONFIDENCE_AMBIGUOUS / math.sqrt(len(candidates)),
                match_type=MATCH_SUFFIX_AMBIGUOUS,
                candidates=candidates,
            )

        # Return None but include candidates for debugging
        return LookupResult(
            symbol=None,
            match_type=MATCH_SUFFIX_AMBIGUOUS,
            candidates=candidates,
        )

    def _lookup_with_path_hints(
        self, module: str, name: str, path_hints: dict[str, str]
    ) -> LookupResult:
        """Look up symbol using Go-style path hints.

        If `module` is an alias in `path_hints`, use the full path to find
        symbols whose file path contains that import path.

        Args:
            module: The module alias (e.g., "pb").
            name: The symbol name.
            path_hints: Dict mapping alias -> full import path.

        Returns:
            LookupResult if found via path hints.
        """
        if module not in path_hints:
            return LookupResult(symbol=None)

        import_path = path_hints[module]

        # Convert import path to directory hint (last component)
        # e.g., "github.com/foo/bar" -> "bar"
        dir_hint = import_path.rstrip("/").rsplit("/", 1)[-1]

        # Search for symbols with matching name whose path contains the hint
        self._ensure_name_index()
        assert self._name_index is not None

        candidates_keys = self._name_index.get(name, [])
        for key in candidates_keys:
            symbol = self.registry[key]
            if dir_hint in symbol.path:
                return LookupResult(
                    symbol=symbol,
                    confidence=self.CONFIDENCE_PATH_HINT,
                    match_type=MATCH_PATH_HINT,
                )

        return LookupResult(symbol=None)

    def _ensure_suffix_index(self) -> None:
        """Build suffix index lazily on first use.

        The suffix index maps each possible module suffix to all
        (module, name) keys that have that suffix.

        For module "backend.app.crud", we index:
        - "crud" -> [(backend.app.crud, *)]
        - "app.crud" -> [(backend.app.crud, *)]
        - "backend.app.crud" -> [(backend.app.crud, *)]
        """
        if self._suffix_index is not None:
            return

        # The index describes the REGISTRY, so it is cached against the
        # registry rather than against this resolver. ``lookup_symbol`` builds
        # a fresh resolver per call, so a resolver-local index would be rebuilt
        # per lookup: O(lookups x registry), both factors growing with file
        # count, which dominates runtime on large repositories.
        # (history: WI-bavuz)
        entry = _registry_indexes(self.registry)
        if entry.suffix is None:
            # Built into the holder every resolver of this registry shares.
            with kept_work.filling(_registry_indexes, id(self.registry)):
                index: dict[str, list[tuple[str, str]]] = {}
                for module, name in self.registry.keys():
                    parts = module.split(".")
                    # Generate all suffixes (including the full module name)
                    for i in range(len(parts)):
                        index.setdefault(".".join(parts[i:]), []).append(
                            (module, name)
                        )
                entry.suffix = index
        self._suffix_index = entry.suffix

    def _ensure_name_index(self) -> None:
        """Build name index lazily on first use.

        The name index maps each symbol name to all (module, name) keys
        with that name. Used for name-only lookups and disambiguation.
        """
        if self._name_index is not None:
            return

        # Shared on the same terms as the suffix index (WI-bavuz).
        entry = _registry_indexes(self.registry)
        if entry.name is None:
            with kept_work.filling(_registry_indexes, id(self.registry)):
                index: dict[str, list[tuple[str, str]]] = {}
                for module, name in self.registry.keys():
                    index.setdefault(name, []).append((module, name))
                entry.name = index
        self._name_index = entry.name

    def module_in_tree(self, module: str) -> bool:
        """Whether an absolute import of *module* lands in the registry's tree (WI-gabak).

        True when the module's TOP-LEVEL package is the top-level package of a
        registered module. Root-anchored on purpose, the way Python resolves an
        absolute import from a source root: ``mlflow.protos.x_pb2`` is in the
        tree of a registry holding ``mlflow.entities.assessment`` although the
        generated module defines no symbol of its own, while ``tensorflow`` is
        NOT in it although the registry holds the flavour ``mlflow.tensorflow``
        -- a suffix or substring match would have called every integration
        mlflow mirrors as a flavour in-tree. A package rooted below a nested
        layout counts when its modules were registered from their source root
        (``clint.rules.k`` for ``dev/clint/src/clint/rules/k.py``); a layout
        registered from the repository root (``dev.clint...``) is not found
        here and is the caller's second test, the suffix-aware :meth:`lookup`.

        Asked of an import before a path is minted under it; a top-level
        package that shares its name with an external one (a repository with
        its own ``mock`` package importing the external ``mock``) answers
        in-tree, the conservative side, which keeps the placeholder it had.
        Built once per registry beside the suffix index (WI-bavuz).
        """
        self._ensure_top_level_index()
        assert self._top_level_index is not None
        return module.split(".", 1)[0] in self._top_level_index

    def _ensure_top_level_index(self) -> None:
        """Build the top-level-package index lazily (see :meth:`module_in_tree`)."""
        if self._top_level_index is not None:
            return
        entry = _registry_indexes(self.registry)
        if entry.top_levels is None:
            with kept_work.filling(_registry_indexes, id(self.registry)):
                entry.top_levels = frozenset(
                    module.split(".", 1)[0] for module, _name in self.registry.keys()
                )
        self._top_level_index = entry.top_levels

    def clear_indexes(self) -> None:
        """Clear cached indexes.

        Call this if the underlying registry is modified after resolver
        creation (not recommended - prefer creating a new resolver).
        """
        self._suffix_index = None
        self._name_index = None
        self._top_level_index = None
        # The indexes are shared per registry (WI-bavuz), so clearing only this
        # resolver's attributes would leave the next resolver over the same
        # registry reading the very index the caller asked to discard.
        _INDEX_CACHE.pop(id(self.registry), None)


class HolderRegistry(_SymbolDict):
    """A name -> symbol registry that remembers every holder of a name (WI-gizon).

    As a ``dict`` it answers what a plain registry answers, the last symbol
    written under a name, so code that reads it directly (and the analyzers
    that override ``register_symbol`` and write into it) works unchanged.
    Beside that it keeps ``holders``: every distinct symbol written under each
    name, in order. :class:`NameResolver` reads ``holders`` so that a name two
    declarations hold is a tie it can see, not the survivor of an overwrite
    returned at confidence 1.0 (ADR-0064: unresolved beats a guess). Every
    write path records: item assignment, ``update``, ``setdefault`` and the
    constructor; deleting or popping a name forgets its holders.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.holders: dict[str, list[Symbol]] = {}
        self.update(*args, **kwargs)

    def __setitem__(self, name: str, symbol: Symbol) -> None:
        super().__setitem__(name, symbol)
        held = self.holders.setdefault(name, [])
        if not any(h is symbol for h in held):
            held.append(symbol)

    def update(self, *args: Any, **kwargs: Any) -> None:
        for name, symbol in dict(*args, **kwargs).items():
            self[name] = symbol

    def setdefault(self, name: str, default: Symbol) -> Symbol:
        if name not in self:
            self[name] = default
        return self[name]

    def __delitem__(self, name: str) -> None:
        super().__delitem__(name)
        self.holders.pop(name, None)

    def pop(self, name: str, *default: Any) -> Any:
        self.holders.pop(name, None)
        return super().pop(name, *default)


def _holders(registry: dict[str, Symbol], key: str) -> list[Symbol]:
    """Every symbol a registry holds under ``key``: all of them for a
    :class:`HolderRegistry`, the one value for a plain dict."""
    held = getattr(registry, "holders", None)
    if held is not None and key in held:
        return list(held[key])
    return [registry[key]]


class NameResolver:
    """Symbol resolver for string-keyed registries (dict[str, Symbol]).

    Used by JS/TS, Java, C#, Kotlin, Rust, and other analyzers where symbols
    are indexed by their name or qualified name (e.g., "MyClass.method").

    Suffix matching helps find "ClassName.method" when looking up "method",
    or "pkg.ClassName.method" when looking up "ClassName.method".

    Example
    -------
    ```python
    from hypergumbo_core.symbol_resolution import NameResolver

    # Registry keyed by name/qualified name
    global_symbols = {"MyClass.doWork": symbol, "utils.helper": symbol2}
    resolver = NameResolver(global_symbols)

    # Exact lookup
    result = resolver.lookup("MyClass.doWork")  # Found with confidence 1.0

    # Suffix matching: "doWork" finds "MyClass.doWork"
    result = resolver.lookup("doWork")  # Found with confidence 0.85
    ```
    """

    # Confidence multipliers for different match types
    CONFIDENCE_EXACT = 1.0
    CONFIDENCE_SUFFIX = 0.85
    CONFIDENCE_PATH_HINT = 0.90
    CONFIDENCE_AMBIGUOUS = 0.70

    def __init__(self, registry: dict[str, Symbol]) -> None:
        """Initialize resolver with a string-keyed symbol registry.

        Args:
            registry: Dict mapping symbol_name -> Symbol.
                      Keys can be simple names ("foo") or qualified ("Class.foo").
        """
        self.registry = registry
        self._suffix_index: dict[str, list[str]] | None = None
        #: The file whose calls are being resolved, as every form a symbol's
        #: path may take (absolute, repository-relative). Set by the analyzer
        #: base class before each file's edge pass; the own-file step reads it
        #: when a caller passes no ``caller_path``.
        self.current_file: tuple[str, ...] = ()

    def holders(self, name: str) -> list[Symbol]:
        """Every symbol the registry holds under exactly ``name`` (empty when
        none): all of them for a :class:`HolderRegistry`, the one value for a
        plain dict."""
        return _holders(self.registry, name) if name in self.registry else []

    def lookup(
        self,
        name: str,
        *,
        allow_suffix: bool = True,
        path_hint: str | None = None,
        path_hints: list[str] | None = None,
        caller_path: str | None = None,
        admit: Callable[[Symbol], bool] | None = None,
    ) -> LookupResult:
        """Look up a symbol by name with optional suffix matching.

        Tries strategies in order:
        1. Exact match on name (skipped if path_hints provided and no match)
        2. Suffix matching with path hint disambiguation (if allow_suffix=True)

        Args:
            name: The symbol name to look up.
            allow_suffix: Whether to try suffix matching as fallback.
            path_hint: Optional path substring to prefer among candidates.
            path_hints: Optional list of path substrings from import
                declarations.  When provided, exact matches are only returned
                if their path matches at least one hint; otherwise we fall
                through to suffix matching where ALL candidates (including
                the exact-match symbol) are checked against the hints.  This
                lets callers with import scope (e.g., D ``import errors;``)
                disambiguate identically-named symbols across files.
            caller_path: Optional path of the calling file.  When the caller
                is in a non-test file and candidates include both test-file
                and production-file symbols, production candidates are
                preferred.  This prevents false positives like
                ``server.startup()`` resolving to ``LogCleanerTest.startup()``
                instead of ``Server.startup()``. Without one, the file the
                analyzer base class set in ``current_file`` is the caller's.
            admit: A filter on what the call can reach, as
                ``ListNameResolver.lookup`` takes: candidates it refuses are
                not candidates at all, before any other rule (llvm_ir admits
                a ``define`` before a ``declare``).

        Returns:
            LookupResult with the found symbol and match metadata.
        """
        # A single ``path_hint`` is the call site naming where its target is
        # (a qualifier, a receiver's module): the caller's own file is no
        # evidence against it. A list (``path_hints``) is the file's import
        # scope, which the own file comes before.
        if path_hint and not path_hints:
            own_paths: set[str] = set()
        else:
            own_paths = {caller_path} if caller_path else set(self.current_file)
        # Strategy 1: Exact match (O(1))
        held = self.holders(name)
        if admit is not None:
            held = [h for h in held if admit(h)]
        if held:
            if len(held) > 1:
                # Several declarations hold the name: a tie, never the one
                # registered last (WI-gizon).
                return _choose_among(
                    held, path_hints or ([path_hint] if path_hint else None),
                    own_paths, MATCH_AMBIGUOUS, self.CONFIDENCE_PATH_HINT,
                )
            exact_sym = held[0]
            # If caller provided import-scope hints, verify the exact match
            # is in an imported module.  If not, fall through to suffix
            # matching so that ALL candidates are checked.
            if path_hints:
                if any(h in exact_sym.path for h in path_hints):
                    return LookupResult(
                        symbol=exact_sym,
                        confidence=self.CONFIDENCE_EXACT,
                    )
                # else: fall through — exact match is NOT in an imported module
            else:
                return LookupResult(
                    symbol=exact_sym,
                    confidence=self.CONFIDENCE_EXACT,
                )

        # Strategy 2: Suffix matching
        if allow_suffix:
            # Merge single path_hint into hints list for unified handling
            effective_hints = path_hints
            if path_hint and not effective_hints:
                effective_hints = [path_hint]
            result = self._lookup_suffix(
                name, path_hint=None, path_hints=effective_hints,
                caller_path=caller_path or (self.current_file[-1] if self.current_file else None),
                own_paths=own_paths, admit=admit,
            )
            if result.found or result.candidates:
                return result

        return LookupResult(symbol=None)

    def _lookup_suffix(
        self,
        name: str,
        path_hint: str | None,
        path_hints: list[str] | None = None,
        caller_path: str | None = None,
        own_paths: set[str] | None = None,
        admit: Callable[[Symbol], bool] | None = None,
    ) -> LookupResult:
        """Look up symbol using suffix matching.

        Finds any key whose suffix (after separator splits) matches
        ``name``.  Separators: ``.``, ``::``, ``#``, ``\\``, ``:``.
        For example, ``'doWork'`` matches ``'MyClass.doWork'``, and
        ``'compute'`` matches ``'Diff::compute'``.

        When ``caller_path`` is provided and is a non-test file, candidates
        from test files are deprioritized: non-test candidates are preferred
        if any exist.  Test-file callers get no such preference (test code
        legitimately calls test utilities).

        Args:
            name: The symbol name suffix to match.
            path_hint: Optional single path substring to prefer among candidates.
            path_hints: Optional list of path substrings (e.g., from imports)
                to prefer among candidates.  Takes precedence over path_hint.
            caller_path: Optional path of the calling file for test-path
                preference filtering.

        Returns:
            LookupResult with suffix match or None.
        """
        self._ensure_suffix_index()
        assert self._suffix_index is not None

        candidates_keys = self._suffix_index.get(name, [])
        if not candidates_keys:
            return LookupResult(symbol=None)

        pairs = [(sym, key) for key in candidates_keys for sym in _holders(self.registry, key)
                 if admit is None or admit(sym)]
        if not pairs:
            return LookupResult(symbol=None)
        candidates = [sym for sym, _ in pairs]
        candidates_keys = [key for _, key in pairs]

        # Test-path preference: when caller is non-test, prefer non-test candidates
        if (
            caller_path
            and not is_test_path(caller_path)
            and len(candidates) > 1
        ):
            non_test_pairs = [
                (c, k) for c, k in zip(candidates, candidates_keys, strict=True)
                if not is_test_node(c.path, c.meta)
            ]
            if non_test_pairs:
                candidates = [p[0] for p in non_test_pairs]
                candidates_keys = [p[1] for p in non_test_pairs]

        # Try path hints disambiguation (from imports or single hint).
        # Two-stage matching: (1) file path, (2) registry key (qualified name).
        # Key matching handles C++ same-file disambiguation where
        # path_hint="Parser" matches key "Parser::Initialize" but not
        # "Packager::Initialize" even when both are in parser.cpp.
        all_hints = path_hints or ([path_hint] if path_hint else None)
        key_matched: list[Symbol] = []
        path_matched: list[Symbol] = []
        if all_hints and len(candidates) > 1:
            # Stage 1: filter by file path
            path_matched = [
                c for c in candidates
                if any(h in c.path for h in all_hints)
            ]
            if len(path_matched) == 1:
                return LookupResult(
                    symbol=path_matched[0],
                    confidence=self.CONFIDENCE_PATH_HINT,
                    match_type=MATCH_PATH_HINT,
                    candidates=candidates,
                )
            # Stage 2: filter by registry key (qualified symbol name)
            key_matched = [
                c for c, k in zip(candidates, candidates_keys, strict=True)
                if any(h in k for h in all_hints)
            ]
            if len(key_matched) == 1:
                return LookupResult(
                    symbol=key_matched[0],
                    confidence=self.CONFIDENCE_PATH_HINT,
                    match_type=MATCH_PATH_HINT,
                    candidates=candidates,
                )
        if len(candidates) == 1:
            return LookupResult(
                symbol=candidates[0],
                confidence=self.CONFIDENCE_SUFFIX,
                match_type=MATCH_SUFFIX,
                candidates=candidates,
            )

        # Multiple, and no hint named one: the hints narrow the set but pick
        # nothing (WI-rovol: the first of several under a hint is a guess).
        # Then no guess unless exactly one is in the caller's own file
        # (module docstring).
        return _choose_among(
            candidates, None, own_paths if own_paths is not None else (
                {caller_path} if caller_path else set()),
            MATCH_SUFFIX_AMBIGUOUS, self.CONFIDENCE_PATH_HINT,
            narrowed=key_matched or path_matched,
        )

    # Regex that splits qualified names on any language separator.
    # ``::`` must precede ``:`` so the longer match wins.
    # Covers: ``.`` (Java/JS/C#/Scala/Swift/Groovy), ``::`` (Rust/C++/Perl),
    # ``#`` (Ruby), ``\\`` (Hack/PHP), ``:`` (Luau/Lua).
    _SEPARATOR_RE = re.compile(r"::|[.#\\:]")

    def _ensure_suffix_index(self) -> None:
        """Build suffix index lazily on first use.

        The suffix index maps each possible name suffix to all keys that
        have that suffix. Splits on ``.``, ``::``, ``#``, ``\\``, and
        ``:`` to support all language-specific qualified name separators.

        For key ``crate::Diff::compute``, we index:
        - ``"compute"`` → [``"crate::Diff::compute"``]
        - ``"Diff::compute"`` → [``"crate::Diff::compute"``]
        - ``"crate::Diff::compute"`` → [``"crate::Diff::compute"``]

        Suffixes use the **original separator** from the key string, so
        ``"Diff::compute"`` (not ``"Diff.compute"``) is indexed.
        """
        if self._suffix_index is not None:
            return

        self._suffix_index = {}
        for key in self.registry.keys():
            self._index_key_suffixes(key)

    def _index_key_suffixes(self, key: str) -> None:
        """Index a key by all its name suffixes.

        Walks the key backwards from the rightmost part, extracting each
        suffix as a substring of the original key. This preserves the
        original separator characters.

        Keys with no separators are also indexed (the full key is its own
        suffix). This is needed when path hints cause the exact-match path
        to be skipped — suffix matching must still find the bare key.
        """
        parts = self._SEPARATOR_RE.split(key)
        # Walk backwards through the key to find suffix start positions.
        # For "crate::Diff::compute" with parts ["crate","Diff","compute"]:
        #   i=2 → pos points to "compute"
        #   i=1 → pos points to "Diff::compute"
        #   i=0 → pos points to "crate::Diff::compute"
        assert self._suffix_index is not None
        pos = len(key)
        for i in range(len(parts) - 1, -1, -1):
            part_len = len(parts[i])
            pos -= part_len
            suffix = key[pos:]
            if suffix not in self._suffix_index:
                self._suffix_index[suffix] = []
            self._suffix_index[suffix].append(key)
            # Skip the separator before this part
            if pos > 0:
                sep_len = 2 if key[pos - 2:pos] == "::" else 1
                pos -= sep_len

    def clear_indexes(self) -> None:
        """Clear cached indexes."""
        self._suffix_index = None


def _path_component_suffix_match(
    symbol_path: str,
    hint_parts: list[str],
) -> bool:
    """Return True if ``hint_parts`` is a path-component suffix of dirname(symbol_path).

    A path-component suffix is a sequence of consecutive directory names
    ending at the last directory of the symbol's containing folder.  This
    is the structurally correct semantic for matching imports against
    files: an import like ``github.com/foo/api`` should match files
    whose immediate parent directory is ``api``, NOT files deeper inside
    ``api/v2/client/``.

    Substring matching admits false positives because the bare name
    appears anywhere in the path; component anchoring rejects them.

    Edge cases:
      - Empty hint_parts → False (no signal).
      - Hint longer than dirname → False.
      - File with no parent directory (basename only) → False unless
        hint_parts is empty (already handled above).
    """
    if not hint_parts:
        return False
    # Drop empty components introduced by leading slashes (e.g.
    # ``/repo/api/api.go`` → ``['', 'repo', 'api', 'api.go']``).
    path_components = [p for p in symbol_path.split("/") if p]
    # The dirname is everything except the file basename (last component).
    if len(path_components) < 2:
        return False
    dir_components = path_components[:-1]
    if len(hint_parts) > len(dir_components):
        return False
    return dir_components[-len(hint_parts):] == hint_parts


class ListNameResolver:
    """Symbol resolver for list-valued registries (dict[str, list[Symbol]]).

    Used by Go and other analyzers where multiple symbols can share the same
    name. This resolver handles disambiguation among candidates using path
    hints derived from import statements.

    Example
    -------
    ```python
    from hypergumbo_core.symbol_resolution import ListNameResolver

    # Registry with multiple symbols per name
    global_symbols = {
        "Register": [grpc_symbol, http_symbol],
        "Init": [pkg1_init, pkg2_init],
    }
    resolver = ListNameResolver(global_symbols)

    # Lookup with path hint for disambiguation
    result = resolver.lookup("Register", path_hint="grpc")
    # Returns grpc_symbol with confidence 0.90
    ```
    """

    # Confidence multipliers for different match types
    CONFIDENCE_EXACT = 1.0
    CONFIDENCE_PATH_HINT = 0.90
    # Not used by ``lookup``: a ``variants`` tie is graded 1/sqrt(N). Kept so
    # the three resolvers expose the same constants.
    CONFIDENCE_AMBIGUOUS = 0.70

    def __init__(
        self,
        registry: dict[str, list[Symbol]],
        ambiguity_threshold: int | None = None,
        variants: bool = False,
    ) -> None:
        """Initialize resolver with a list-valued symbol registry.

        Args:
            registry: Dict mapping symbol_name -> list of Symbol objects.
            ambiguity_threshold: When set, if the candidate count for a name
                meets or exceeds this value and no path_hint disambiguates,
                return an unresolved result even when one candidate is in the
                caller's own file or ``variants`` would pick one. Set to 3 to
                guard against common method name false positives (Get, Set,
                Close, String).
            variants: The registry's same-named entries are VARIANTS of one
                declaration, not different symbols -- Go's package scope, where
                two package-level ``func platform`` can only be build-constraint
                alternatives (``p_linux.go`` / ``p_darwin.go``). Then a tie is
                no guess between targets: the first by path is returned,
                graded ``1/sqrt(N)`` (match_type ``ambiguous``).
        """
        self.registry = registry
        self.ambiguity_threshold = ambiguity_threshold
        self.variants = variants

    @staticmethod
    def _narrow(
        candidates: list[Symbol], path_hint: str | None,
    ) -> tuple[Symbol | None, list[Symbol]]:
        """(the one candidate a path hint selects, or None; the narrowed set)."""
        # Multiple candidates - try to disambiguate with path hint.
        # Track the best (smallest) narrowed candidate set: narrowing from
        # 10 -> 2 candidates means only 2 symbols are in the matching package,
        # which is what the ambiguity guard in ``lookup`` / ``too_ambiguous``
        # counts.
        #
        # Path matching is COMPONENT-ANCHORED: the hint must match a
        # path-component suffix of the candidate's containing directory,
        # not a free-form substring.  Substring matching admits false
        # positives — e.g., hint ``api`` would match every file under
        # ``api/v2/client/<x>/`` because the substring ``api`` appears
        # anywhere in the path.  Component anchoring requires the hint's
        # segments to be the LAST segments of the dirname.
        narrowed = candidates
        if path_hint:
            # Try progressively longer suffixes of the path hint.
            # Start with just the last segment, extend toward the full path.
            # e.g., for "github.com/example/src/zzz_correct/genproto", try:
            #   1. "genproto" (shortest, last component)
            #   2. "zzz_correct/genproto"
            #   3. "src/zzz_correct/genproto"
            #   4. "github.com/example/src/zzz_correct/genproto" (full)
            path_parts = path_hint.rstrip("/").split("/")

            for i in range(len(path_parts) - 1, -1, -1):
                suffix_parts = path_parts[i:]
                matching = [
                    c for c in candidates
                    if _path_component_suffix_match(c.path, suffix_parts)
                ]
                if len(matching) == 1:
                    return matching[0], matching
                if 1 < len(matching) < len(narrowed):
                    narrowed = matching

        return None, narrowed

    def too_ambiguous(self, name: str, *, path_hint: str | None = None) -> bool:
        """Whether the ambiguity guard alone refuses ``name``.

        True when ``ambiguity_threshold`` is set and the candidates a path
        hint leaves number at least the threshold. For callers that ask "is
        this name defined on too many types to bind by spelling?" before
        trying other binds (a local symbol, an exact key): ``lookup``'s own
        unresolved result also covers a two-way tie with no in-file evidence,
        which is not that question.
        """
        candidates = self.registry.get(name, [])
        if self.ambiguity_threshold is None or len(candidates) < 2:
            return False
        unique, narrowed = self._narrow(candidates, path_hint)
        return unique is None and len(narrowed) >= self.ambiguity_threshold

    def lookup(
        self,
        name: str,
        *,
        path_hint: str | None = None,
        soft_hint: bool = False,
        caller_path: str | None = None,
        admit: Callable[[Symbol], bool] | None = None,
    ) -> LookupResult:
        """Look up a symbol by name with disambiguation.

        A single candidate is returned (``exact``) unless a ``path_hint`` names
        another package. Among several, a path hint that narrows them to one
        is evidence (``path_hint``); otherwise exactly one candidate in the
        caller's own file is (``caller_file``). Anything else would be a
        guess, and is unresolved with its candidates kept (module docstring).

        Args:
            name: The symbol name to look up.
            path_hint: Optional import path. Candidates are matched on whole
                trailing directory components; a lone candidate outside the
                hint is a different symbol that happens to share the name.
            soft_hint: The hint is a PREFERENCE (a Rust caller's directory),
                not import evidence (a Go import path): a lone candidate
                outside it is still returned, as ``soft_hint_fallback`` at
                reduced confidence. Such a hit is right when the receiver is
                of the candidate's type (``backend.lookup()`` on a parameter
                typed ``DNSBackend``) and wrong when it is not; the resolver
                cannot see the receiver's type, so it keeps the hit, marked
                by its match type, rather than dropping it. (history: WI-jomik)
            caller_path: The calling file, for the in-file evidence a pick
                among several candidates needs.
            admit: The call's SHAPE, as a filter on what it can reach
                (WI-jomik): a package-qualified ``pkg.F()`` cannot call a
                method, so its caller admits no methods. Candidates it refuses
                are not candidates at all, before any other rule.

        Returns:
            LookupResult with the found symbol and match metadata.
        """
        candidates = self.registry.get(name, [])
        if admit is not None:
            candidates = [c for c in candidates if admit(c)]

        if not candidates:
            return LookupResult(symbol=None)

        if len(candidates) == 1:
            # When a path_hint is provided, the caller has evidence that the
            # call targets a specific import package.  If the sole candidate
            # doesn't match the hint, the candidate is a different symbol
            # that happens to share the name (e.g. local MarshalEncoder.Encode
            # vs encoding/json Encode).  Return not-found so the caller can
            # create an unresolved edge.
            if path_hint:
                path_parts = path_hint.rstrip("/").split("/")
                matched = any(
                    _path_component_suffix_match(
                        candidates[0].path, path_parts[i:],
                    )
                    for i in range(len(path_parts) - 1, -1, -1)
                )
                if not matched:
                    if soft_hint:
                        return LookupResult(
                            symbol=candidates[0],
                            confidence=self.CONFIDENCE_PATH_HINT,
                            match_type=MATCH_SOFT_HINT_FALLBACK,
                            candidates=candidates,
                        )
                    return LookupResult(symbol=None)
            return LookupResult(
                symbol=candidates[0],
                confidence=self.CONFIDENCE_EXACT,
                candidates=candidates,
            )

        unique, narrowed = self._narrow(candidates, path_hint)
        if unique is not None:
            return LookupResult(
                symbol=unique,
                confidence=self.CONFIDENCE_PATH_HINT,
                match_type=MATCH_PATH_HINT,
                candidates=candidates,
            )

        # Ambiguity guard: when the NARROWED candidate count meets or
        # exceeds the threshold, return unresolved even if one candidate is
        # in the caller's file: a name defined on this many types is not
        # bound by its spelling (common method names: Get, Set, Close).
        if (
            self.ambiguity_threshold is not None
            and len(narrowed) >= self.ambiguity_threshold
        ):
            return LookupResult(
                symbol=None,
                match_type=MATCH_AMBIGUOUS,
                candidates=candidates,
            )

        own = _caller_file_pick(narrowed, caller_path)
        if own is not None:
            return LookupResult(
                symbol=own,
                confidence=self.CONFIDENCE_PATH_HINT,
                match_type=MATCH_CALLER_FILE,
                candidates=candidates,
            )
        if self.variants:
            return LookupResult(
                symbol=sorted(narrowed, key=lambda s: s.path)[0],
                confidence=1.0 / (len(narrowed) ** 0.5),
                match_type=MATCH_AMBIGUOUS,
                candidates=candidates,
            )
        return LookupResult(
            symbol=None,
            match_type=MATCH_AMBIGUOUS,
            candidates=candidates,
        )


def lookup_symbol(
    registry: dict[tuple[str, str], Symbol],
    module: str,
    name: str,
    *,
    path_hints: dict[str, str] | None = None,
    allow_suffix: bool = True,
) -> Symbol | None:
    """Convenience function for one-off lookups.

    Repeated calls over one registry share its suffix and name indexes
    (``_INDEX_CACHE``), so they do not rebuild them; a long-lived
    SymbolResolver instance still saves the per-call construction.

    Args:
        registry: The symbol registry.
        module: Module name from import statement.
        name: Symbol name to look up.
        path_hints: Optional Go-style path hints.
        allow_suffix: Whether to try suffix matching.

    Returns:
        The found Symbol, or None.
    """
    resolver = SymbolResolver(registry)
    result = resolver.lookup(module, name, path_hints=path_hints, allow_suffix=allow_suffix)
    return result.symbol


def lookup_name(
    registry: dict[str, Symbol],
    name: str,
    *,
    allow_suffix: bool = True,
    path_hint: str | None = None,
) -> Symbol | None:
    """Convenience function for one-off name lookups.

    For repeated lookups, prefer creating a NameResolver instance
    to benefit from index caching.

    Args:
        registry: The symbol registry (string-keyed).
        name: Symbol name to look up.
        allow_suffix: Whether to try suffix matching.
        path_hint: Optional path substring to prefer.

    Returns:
        The found Symbol, or None.
    """
    resolver = NameResolver(registry)
    result = resolver.lookup(name, allow_suffix=allow_suffix, path_hint=path_hint)
    return result.symbol
