# SPDX-License-Identifier: AGPL-3.0-or-later
"""Role-view specs: the bounded YAML vocabulary behind ``hypergumbo view``.

A role view is a map drawn for one reader with one job (a newcomer finding
their way, a maintainer planning a refactor, someone tracing a feature, an
auditor looking for the boundaries), compiled from the survey into D2 source.
This module owns what a view spec may SAY; :mod:`role_view_select` owns what
a spec SELECTS and :mod:`d2_emit` how the result is written.

THE STATE SPACE IS BOUNDED ON PURPOSE. A spec chooses, from closed lists:

* ``select`` -- filters over axes the survey already declares, and only
  those: ``edge_types`` (the ADR-0023 registry), ``symbol_kinds`` (ADR-0027),
  ``tiers`` (the four supply-chain tier names), ``access_modes`` (ADR-0038),
  ``languages`` and ``frameworks`` (free names, since both are open sets the
  survey reports), and ``path_globs``. Values within one key are ORed, keys
  are ANDed. A spec cannot invent a field to filter on.
* ``landmarks`` -- named strategies, each a fixed shape: ``top_by_centrality``
  (a count), ``entrypoint_roles`` (ADR-0063 role names), ``always_include``
  (path globs and symbol kinds), ``seeds`` (symbol ids or names, added to the
  ``--entry`` seed), ``slice`` (a forward or reverse walk from the seeds,
  with a hop bound) and ``io_boundaries`` (ADR-0050 boundary names, or
  ``all``).
* ``suppress`` -- enumerated knobs: ``hide_tests``,
  ``hide_below_centrality_percentile``, ``hide_supply_chain_tiers`` and
  ``max_nodes``.
* ``connect`` (``direct`` | ``trails``), ``group_by``, ``node_label`` and
  ``edge_label`` -- enums.

Visual encoding (colour, shape, line style, layout direction) is not in the
vocabulary at all: the emitter owns it, so a spec changes what is on the map,
never what the map looks like. An unknown key, or a value outside its list,
is refused naming the file and the key (:class:`RoleViewSpecError`, a
:class:`~hypergumbo_core.yaml_catalogs.CatalogueError`, so ``cli.main`` maps
it to exit 2 like every other catalogue refusal). A misspelt key silently
ignored would draw a different map from the one its author meant.

WHERE SPECS COME FROM. Three places, by tier name (ADR-0061): the built-in
starter pack in ``role_views/`` inside the package; the user's own channel,
``$XDG_CONFIG_HOME/hypergumbo/role_views.d/`` (``catalogue_home``), whose
files replace a built-in view of the same ``name``; and a file named on the
command line with ``--spec``. The in-repo tier (``<repo>/.hypergumbo/``) is
NOT read: a view spec in a cloned repository could hide tiers or I/O from the
security view and make that repository's audit map look clean, which is the
harm ADR-0061 ruling 2 guards against, and the opt-in it rules for in-repo
data is not built for this family. ``--spec`` is the reader's own choice of
file, so it needs none.

THE MAP HAS A SIZE LIMIT. A map with more than :data:`NODE_CEILING` places
is not a map any reader can take in, so ``max_nodes`` above it is refused
and a spec without one gets :data:`DEFAULT_MAX_NODES`.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .catalogue_home import user_channel_files
from .edge_types import EDGE_TYPES
from .entrypoint_kinds import ENTRYPOINT_ROLES
from .io_boundary_types import IO_BOUNDARY_TYPES
from .ir import VALID_ACCESS_MODES, _TIER_NAMES
from .symbol_kinds import SYMBOL_KINDS
from .yaml_catalogs import CatalogueError, read_catalogue_yaml

__all__ = [
    "CONNECT_MODES",
    "DEFAULT_MAX_NODES",
    "EDGE_LABELS",
    "FAMILY",
    "GROUP_BY",
    "IO_ALL",
    "NODE_CEILING",
    "NODE_LABELS",
    "SEED_MODES",
    "SLICE_DIRECTIONS",
    "TIER_NAMES",
    "Landmarks",
    "RoleViewSpecError",
    "Selection",
    "SliceSpec",
    "SpecSource",
    "Suppression",
    "ViewSpec",
    "discover_specs",
    "glob_match",
    "load_spec_file",
    "parse_spec",
    "starter_dir",
]

#: The catalogue family (``yaml_catalogs.YAML_CATALOGS``) and its directory.
FAMILY = "role_views"

#: More places than this is not a map a reader can take in.
NODE_CEILING = 200
#: ``max_nodes`` for a spec that names none.
DEFAULT_MAX_NODES = 60
#: The deepest a ``slice`` landmark may walk.
MAX_SLICE_HOPS = 8

GROUP_BY = ("package", "file", "supply_chain_tier", "framework", "language", "none")
NODE_LABELS = ("name", "name_and_kind", "name_and_io")
EDGE_LABELS = ("none", "type", "type_and_line", "type_and_access_mode")
CONNECT_MODES = ("direct", "trails")
SEED_MODES = ("none", "optional", "required")
SLICE_DIRECTIONS = ("forward", "reverse")
IO_ALL = "all"

TIER_NAMES = tuple(_TIER_NAMES[t] for t in sorted(_TIER_NAMES))
_EDGE_TYPE_NAMES = frozenset(s.name for s in EDGE_TYPES)
_SYMBOL_KIND_NAMES = frozenset(s.name for s in SYMBOL_KINDS)
_ROLE_NAMES = tuple(r.name for r in ENTRYPOINT_ROLES)
_IO_NAMES = tuple(s.name for s in IO_BOUNDARY_TYPES)

_TOP_KEYS = frozenset({
    "name", "title", "description", "population", "seed", "select",
    "landmarks", "suppress", "connect", "group_by", "node_label",
    "edge_label",
})
_SELECT_KEYS = frozenset({
    "edge_types", "symbol_kinds", "tiers", "access_modes", "languages",
    "frameworks", "path_globs",
})
_LANDMARK_KEYS = frozenset({
    "top_by_centrality", "entrypoint_roles", "always_include", "seeds",
    "slice", "io_boundaries",
})
_ALWAYS_KEYS = frozenset({"path_globs", "symbol_kinds"})
_SLICE_KEYS = frozenset({"direction", "max_hops"})
_SUPPRESS_KEYS = frozenset({
    "hide_tests", "hide_below_centrality_percentile",
    "hide_supply_chain_tiers", "max_nodes",
})


class RoleViewSpecError(CatalogueError):
    """A view spec that is unreadable or says something outside the vocabulary."""


@dataclass(frozen=True)
class Selection:
    """What may appear at all. An empty tuple places no limit on that axis."""

    edge_types: tuple[str, ...] = ()
    symbol_kinds: tuple[str, ...] = ()
    tiers: tuple[str, ...] = ()
    access_modes: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    path_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class SliceSpec:
    """A walk from the seeds: which way, and how far."""

    direction: str = "forward"  # axis: bounded-enum
    max_hops: int = 3


@dataclass(frozen=True)
class Landmarks:
    """The places a view must show, by named strategy."""

    top_by_centrality: int = 0
    entrypoint_roles: tuple[str, ...] = ()
    always_include_globs: tuple[str, ...] = ()
    always_include_kinds: tuple[str, ...] = ()
    seeds: tuple[str, ...] = ()
    slice: Optional[SliceSpec] = None
    io_boundaries: tuple[str, ...] = ()


@dataclass(frozen=True)
class Suppression:
    """What a view leaves off, by enumerated knob."""

    hide_tests: bool = True
    hide_below_centrality_percentile: Optional[float] = None
    hide_supply_chain_tiers: tuple[str, ...] = ()
    max_nodes: int = DEFAULT_MAX_NODES


@dataclass(frozen=True)
class ViewSpec:
    """One parsed, validated role view."""

    name: str  # axis: identity
    title: str  # axis: free-text — shown to the reader as the map's heading
    description: str  # axis: free-text — help text only, no consumer branches on it
    population: str  # axis: free-text — the caption naming what the map counts
    seed: str = "none"  # axis: bounded-enum
    select: Selection = field(default_factory=Selection)
    landmarks: Landmarks = field(default_factory=Landmarks)
    suppress: Suppression = field(default_factory=Suppression)
    connect: str = "trails"  # axis: bounded-enum
    group_by: str = "package"  # axis: bounded-enum
    node_label: str = "name"  # axis: bounded-enum
    edge_label: str = "none"  # axis: bounded-enum


@dataclass(frozen=True)
class SpecSource:
    """Where a discovered spec came from: its file and its tier."""

    path: Path
    tier: str  # axis: bounded-enum


def starter_dir() -> Path:
    """The built-in starter pack's directory inside the package."""
    return Path(__file__).parent / FAMILY


def glob_match(path: str, pattern: str) -> bool:
    """``fnmatch`` where ``**/`` also matches no directory at all.

    ``**/__init__.py`` should match a top-level ``__init__.py`` as well as a
    nested one; ``fnmatch``'s ``*`` already crosses ``/``, so only the empty
    prefix needs the second try.
    """
    if fnmatch.fnmatchcase(path, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:])


def _refuse(origin: str, message: str) -> RoleViewSpecError:
    return RoleViewSpecError(f"{origin}: {message}")


def _check_keys(data: Mapping[str, Any], allowed: frozenset[str], where: str,
                origin: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _refuse(origin, f"unknown key {unknown[0]!r} in {where} "
                              f"(allowed: {', '.join(sorted(allowed))})")


def _mapping(value: Any, where: str, origin: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _refuse(origin, f"{where} must be a mapping")
    return value


def _strings(value: Any, where: str, origin: str,
             allowed: Optional[Sequence[str] | frozenset[str]] = None) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _refuse(origin, f"{where} must be a list of strings")
    if allowed is not None:
        for v in value:
            if v not in allowed:
                shown = sorted(allowed)
                listing = ", ".join(shown[:12]) + (" ..." if len(shown) > 12 else "")
                raise _refuse(origin, f"{v!r} is not a value of {where} ({listing})")
    return tuple(value)


def _choice(value: Any, where: str, origin: str, allowed: Sequence[str],
            default: str) -> str:
    if value is None:
        return default
    if value not in allowed:
        raise _refuse(origin, f"{where} must be one of {', '.join(allowed)}, "
                              f"not {value!r}")
    return str(value)


def _int(value: Any, where: str, origin: str, low: int, high: int,
         default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _refuse(origin, f"{where} must be a whole number from {low} to {high}")
    return value


def _text(value: Any, where: str, origin: str, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise _refuse(origin, f"{where} must be a non-empty string")
    return value.strip()


def _parse_select(raw: Any, origin: str) -> Selection:
    data = _mapping(raw, "select", origin)
    _check_keys(data, _SELECT_KEYS, "select", origin)
    return Selection(
        edge_types=_strings(data.get("edge_types"), "select.edge_types", origin,
                            _EDGE_TYPE_NAMES),
        symbol_kinds=_strings(data.get("symbol_kinds"), "select.symbol_kinds",
                              origin, _SYMBOL_KIND_NAMES),
        tiers=_strings(data.get("tiers"), "select.tiers", origin, TIER_NAMES),
        access_modes=_strings(data.get("access_modes"), "select.access_modes",
                              origin, VALID_ACCESS_MODES),
        languages=_strings(data.get("languages"), "select.languages", origin),
        frameworks=_strings(data.get("frameworks"), "select.frameworks", origin),
        path_globs=_strings(data.get("path_globs"), "select.path_globs", origin),
    )


def _parse_landmarks(raw: Any, origin: str) -> Landmarks:
    data = _mapping(raw, "landmarks", origin)
    _check_keys(data, _LANDMARK_KEYS, "landmarks", origin)
    always = _mapping(data.get("always_include"), "landmarks.always_include", origin)
    _check_keys(always, _ALWAYS_KEYS, "landmarks.always_include", origin)
    slice_spec: Optional[SliceSpec] = None
    if data.get("slice") is not None:
        raw_slice = _mapping(data.get("slice"), "landmarks.slice", origin)
        _check_keys(raw_slice, _SLICE_KEYS, "landmarks.slice", origin)
        slice_spec = SliceSpec(
            direction=_choice(raw_slice.get("direction"), "landmarks.slice.direction",
                              origin, SLICE_DIRECTIONS, "forward"),
            max_hops=_int(raw_slice.get("max_hops"), "landmarks.slice.max_hops",
                          origin, 1, MAX_SLICE_HOPS, 3),
        )
    io = _strings(data.get("io_boundaries"), "landmarks.io_boundaries", origin,
                  (IO_ALL, *_IO_NAMES))
    if IO_ALL in io:
        io = _IO_NAMES
    return Landmarks(
        top_by_centrality=_int(data.get("top_by_centrality"),
                               "landmarks.top_by_centrality", origin, 0,
                               NODE_CEILING, 0),
        entrypoint_roles=_strings(data.get("entrypoint_roles"),
                                  "landmarks.entrypoint_roles", origin, _ROLE_NAMES),
        always_include_globs=_strings(always.get("path_globs"),
                                      "landmarks.always_include.path_globs", origin),
        always_include_kinds=_strings(always.get("symbol_kinds"),
                                      "landmarks.always_include.symbol_kinds",
                                      origin, _SYMBOL_KIND_NAMES),
        seeds=_strings(data.get("seeds"), "landmarks.seeds", origin),
        slice=slice_spec,
        io_boundaries=io,
    )


def _parse_suppress(raw: Any, origin: str) -> Suppression:
    data = _mapping(raw, "suppress", origin)
    _check_keys(data, _SUPPRESS_KEYS, "suppress", origin)
    hide_tests = data.get("hide_tests", True)
    if not isinstance(hide_tests, bool):
        raise _refuse(origin, "suppress.hide_tests must be true or false")
    percentile = data.get("hide_below_centrality_percentile")
    if percentile is not None and (
            isinstance(percentile, bool) or not isinstance(percentile, (int, float))
            or not 0.0 <= float(percentile) < 1.0):
        raise _refuse(origin, "suppress.hide_below_centrality_percentile must be "
                              "a number from 0 up to (not including) 1")
    return Suppression(
        hide_tests=hide_tests,
        hide_below_centrality_percentile=(
            None if percentile is None else float(percentile)),
        hide_supply_chain_tiers=_strings(data.get("hide_supply_chain_tiers"),
                                         "suppress.hide_supply_chain_tiers",
                                         origin, TIER_NAMES),
        max_nodes=_int(data.get("max_nodes"), "suppress.max_nodes", origin, 1,
                       NODE_CEILING, DEFAULT_MAX_NODES),
    )


def parse_spec(data: Mapping[str, Any], origin: str) -> ViewSpec:
    """Validate one spec document and return it parsed.

    ``origin`` names the file (or ``<starter>/name``) in every refusal.
    """
    if not isinstance(data, Mapping):
        raise _refuse(origin, "a view spec must be a mapping")
    _check_keys(data, _TOP_KEYS, "the spec", origin)
    name = _text(data.get("name"), "name", origin, required=True)
    if not all(c.isalnum() or c in "-_" for c in name):
        raise _refuse(origin, "name may hold letters, digits, '-' and '_' only")
    spec = ViewSpec(
        name=name,
        title=_text(data.get("title"), "title", origin, required=False) or name,
        description=_text(data.get("description"), "description", origin,
                          required=False),
        population=_text(data.get("population"), "population", origin,
                         required=False),
        seed=_choice(data.get("seed"), "seed", origin, SEED_MODES, "none"),
        select=_parse_select(data.get("select"), origin),
        landmarks=_parse_landmarks(data.get("landmarks"), origin),
        suppress=_parse_suppress(data.get("suppress"), origin),
        connect=_choice(data.get("connect"), "connect", origin, CONNECT_MODES,
                        "trails"),
        group_by=_choice(data.get("group_by"), "group_by", origin, GROUP_BY,
                         "package"),
        node_label=_choice(data.get("node_label"), "node_label", origin,
                           NODE_LABELS, "name"),
        edge_label=_choice(data.get("edge_label"), "edge_label", origin,
                           EDGE_LABELS, "none"),
    )
    if spec.landmarks.slice is not None and spec.seed == "none":
        raise _refuse(origin, "landmarks.slice walks from the seeds, so seed "
                              "must be optional or required")
    return spec


def load_spec_file(path: Path) -> ViewSpec:
    """Read and validate one spec file."""
    data = read_catalogue_yaml(path, what="view spec", error=RoleViewSpecError)
    return parse_spec(data, str(path))


def discover_specs(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, SpecSource]:
    """Every named view, built-in first, the user's channel replacing by name.

    A spec's name is its ``name:`` key, not its file name, so the file that
    replaces ``onboarding`` may be called anything. Two files of one tier with
    the same name are refused: which one won would depend on sort order.
    """
    found: dict[str, SpecSource] = {}
    tiers = (
        ("built-in", sorted(starter_dir().glob("*.yaml"))),
        ("yours", user_channel_files(FAMILY, environ, home)),
    )
    for tier, paths in tiers:
        seen: dict[str, Path] = {}
        for path in paths:
            name = load_spec_file(path).name
            if name in seen:
                raise RoleViewSpecError(
                    f"{path}: view {name!r} is also defined by {seen[name]}")
            seen[name] = path
            found[name] = SpecSource(path=path, tier=tier)
    return found
