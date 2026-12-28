# SPDX-License-Identifier: AGPL-3.0-or-later
"""YAML-declared function summaries for interprocedural taint propagation (ADR-0017 §4b).

Function summaries describe how data flows through a function's interface
(parameters → return value, parameters → other parameters, parameters → calls).
They bridge intraprocedural DDG analysis and interprocedural taint tracking.

How It Works
------------
1. ``load_function_summaries()`` reads YAML files declaring taint-flow summaries
   for stdlib and framework functions whose source code is not analyzed.
   Three tiers merge by provenance (ADR-0047 ruling 10, ADR-0061 rulings 2-3),
   each file's ``provenance:`` line asked before its directory: built-in rows
   load first; ``provenance: community`` rows only add a name no built-in
   holds and are stamped ``community`` (they never close a branch); rows from
   the user's ``function_summaries.d`` (read only for the default directory)
   load last, win on collision and are stamped ``user_supplied``.
   ``include_community=False`` (``--no-default-overlays``) drops the community
   tier. Each dotted name is also indexed under its last component when that
   short name is free.

2. ``FunctionSummary`` objects describe parameter-to-return flow, parameter
   mutation flow, sanitization effects, and callback propagation.

3. The taint walk consults summaries at call sites for one question
   (``taint._summary_terminates``): does every callee on the line consume the
   tainted value and stop -- a ``side_effect`` summary with no return,
   receiver, callback or sanitizer flow? If so the branch closes. Propagation
   through ``param_to_return`` / ``param_to_self``, sanitizer relabelling and
   callback flow are declared in the schema but not applied by the solver.

4. Functions without summaries are treated as UNKNOWN, not as propagating.
   :func:`get_default_summary` expresses the conservative shape (every
   parameter flows to the return value) but has no production caller —
   applying it would make an empty catalogue change behaviour, which is the
   opposite of what an empty catalogue should do. The one production consumer
   is ``taint._summary_terminates``, a terminate/don't-terminate test.

5. :func:`infer_summary` infers ``param_to_return`` from DDG edges
   (ADR-0017 §4a). It has no production caller yet.

YAML Format
-----------
See ``function_summaries/*.yaml`` files and ADR-0017 §4b for the schema.

A file that does not parse, is not a mapping, carries a ``summaries:`` that is
not a list, or an entry the parser cannot read raises
:class:`~hypergumbo_core.yaml_catalogs.CatalogueError` naming the file, which
the CLI reports as exit 2. Every file is checked as it is read -- shipped, the
user's ``function_summaries.d`` -- so a broken file is never skipped in silence
and never escapes as an uncaught parser exception. An empty file, or a
mapping without ``summaries:`` (a provenance header alone), contributes
nothing and is not an error, matching the taint loaders.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from .. import kept_work
from ..yaml_catalogs import (
    CatalogueError,
    declares_community,
    read_catalogue_yaml,
    reject_unknown_keys,
    unquoted_if_community,
)

logger = logging.getLogger(__name__)


@dataclass
class CallbackFlow:
    """Describes how data flows through a callback parameter.

    Used for higher-order functions like ``Array.map``, ``Promise.then``.
    """

    param_index: int
    caller_to_callback_args: dict[str, list[int]] = field(default_factory=dict)
    callback_return_to_outer_return: bool = False


@dataclass
class SanitizeEffect:
    """Describes a sanitization effect on a parameter.

    When the function is called with a tainted argument at position
    ``param_index``, the taint label is transformed from ``from_taint``
    to ``to_taint``.
    """

    param_index: int
    from_taint: str
    to_taint: str


@dataclass
class FunctionSummary:
    """How a function propagates taint between its interface points.

    Describes data flow from parameters to return values, other parameters,
    and call arguments. Used by the taint solver at call sites.

    Attributes:
        function: Qualified function name (e.g., "JSON.stringify").
        param_to_return: Maps param index → True if param flows to return.
        param_to_self: Maps param index → True if param flows to self/receiver.
        mutates_self: Whether the function mutates its receiver.
        side_effect: The POSITIVE marker that this callee is a modelled dead
            end: the taint stops here and nothing derived from it comes back.
            Named for the shape that dominates the catalogues — ``fmt.Printf``,
            ``console.log``, ``os.Remove`` — but the property
            ``_summary_terminates`` actually reads is "modelled, and it ends
            here", NOT "performs I/O". ``builtins.hasattr`` carries it while
            doing no I/O at all, and that is correct.

            It cannot be inferred from ``param_to_return == {}``, which is why
            it exists: ``builtins.list.pop`` has an empty ``param_to_return``
            and returns its RECEIVER'S content, a flow no field here can
            express. Absent the marker, an empty mapping means "unexpressed",
            not "nothing comes out" — the conservative reading, since a false
            terminating verdict deletes a real finding.
        sanitizes: List of sanitization effects.
        callback: Optional callback flow description.
    """

    function: str
    param_to_return: dict[int, bool] = field(default_factory=dict)
    param_to_self: dict[int, bool] = field(default_factory=dict)
    mutates_self: bool = False
    side_effect: bool = False
    sanitizes: list[SanitizeEffect] = field(default_factory=list)
    callback: Optional[CallbackFlow] = None
    #: True when this entry came from the USER'S channel
    #: (``$XDG_CONFIG_HOME/hypergumbo/function_summaries.d/``), ADR-0047
    #: ruling 10, in a file with no ``provenance: community`` line. Stamped
    #: at LOAD, never read from the YAML, so a file cannot claim to be
    #: shipped. A user-supplied TERMINATING summary closes a branch
    #: that is really open and DELETES a real finding, so verify_claims has to
    #: be able to say whose word a clean answer rests on.
    user_supplied: bool = False
    #: ADR-0061 ruling 2 (WI-tigud): True when this entry came from a file
    #: declaring ``provenance: community`` -- shipped, or left in the user's
    #: channel with the line intact (ruling 3). A terminating summary removes
    #: a finding -- the half an unvouched row may not do -- so the walk never
    #: lets a community summary close a branch. Stamped at load, never read
    #: from the YAML.
    community: bool = False


# Conservative default: all params flow to return
_DEFAULT_SUMMARY = FunctionSummary(function="<default>")


def get_default_summary(function_name: str) -> FunctionSummary:
    """Return a conservative default summary for an undeclared function.

    Conservative assumption: every parameter flows to the return value.
    """
    return FunctionSummary(
        function=function_name,
        param_to_return=dict.fromkeys(range(10), True),
    )


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------

_SUMMARY_CACHE: dict[str, dict[str, FunctionSummary]] = {}


def get_summaries_dir() -> Path:
    """Return the path to the function_summaries/ directory."""
    return Path(__file__).parent


def load_function_summaries(
    search_dir: Optional[Path] = None,
    *,
    include_community: bool = True,
) -> dict[str, FunctionSummary]:
    """Load all function summaries from YAML files in a directory.

    Returns a dict mapping function name → FunctionSummary.
    Caches results to avoid repeated disk I/O.

    ``include_community=False`` leaves the COMMUNITY files out -- shipped, or
    in the user's channel still declaring the line -- what
    ``--no-default-overlays`` asks of every family (ADR-0061 ruling 5,
    INV-fikoh). The two answers are cached apart.
    """
    search = search_dir or get_summaries_dir()
    cache_key = f"{search}|community={include_community}"
    kept_work.used(load_function_summaries, cache_key)
    if cache_key in _SUMMARY_CACHE:
        return _SUMMARY_CACHE[cache_key]
    with kept_work.filling(load_function_summaries, cache_key):
        _SUMMARY_CACHE[cache_key] = _read_function_summaries(
            search, search_dir, include_community)
    return _SUMMARY_CACHE[cache_key]


def _read_function_summaries(search: Path, search_dir: Optional[Path],
                             include_community: bool) -> dict[str, FunctionSummary]:
    """What :func:`load_function_summaries` keeps for ``search``."""
    result: dict[str, FunctionSummary] = {}
    if not search.is_dir():
        return result

    # ADR-0047 ruling 10 (WI-sofov). The user's entries load AFTER the shipped
    # ones so they win on a name collision, and they are stamped
    # ``user_supplied`` at merge rather than read from the file -- a summary
    # cannot declare itself vouched-for (a channel file still declaring
    # ``provenance: community`` is not theirs; see ``_rank``). Only when the
    # DEFAULT directory is being loaded, so an explicit ``search_dir`` (tests,
    # and any caller asking about one particular tree) still means exactly
    # that.
    paths = sorted(search.glob("*.yaml"))
    user_paths: "list[Path]" = []
    if search_dir is None:
        from ..catalogue_home import user_channel_files
        user_paths = user_channel_files("function_summaries")
        paths = [*paths, *user_paths]

    loaded: "list[tuple[Path, dict[str, Any], list[FunctionSummary]]]" = []
    for yaml_path in paths:
        data, summaries = _read_summary_file(yaml_path)
        if summaries:
            loaded.append((yaml_path, data, summaries))

    # ADR-0061 ruling 2: a COMMUNITY row only adds. Community files load after
    # the built-in ones and take a name -- full or short -- only when no
    # built-in row holds it, so which file happens to sort first cannot decide
    # whose word a summary is. The user's files still load last and win.
    #
    # Ruling 3: the tier is the file's own provenance line, asked FIRST, so a
    # community file copied into function_summaries.d is still community --
    # adds only, never closes a branch, dropped by ``include_community=False``
    # -- and deleting the line is what makes it the user's. Asking the
    # directory first stamped such a file ``user_supplied``: its terminating
    # summary closed a branch on nobody's word and survived
    # --no-default-overlays.
    def _rank(item: "tuple[Path, dict[str, Any], list[FunctionSummary]]") -> int:
        if declares_community(item[1]):
            return 1
        return 2 if item[0] in user_paths else 0

    ranked = sorted(((_rank(item), item) for item in loaded),
                    key=lambda pair: pair[0])
    from ..library_signatures import hidden_type_tokens, user_community_languages
    hidden = {name: token for language in user_community_languages()
              for name, token in hidden_type_tokens(language).items()}
    if not include_community:
        ranked = [pair for pair in ranked if pair[0] != 1]
    for rank, (_path, _data, summaries) in ranked:
        for summary in summaries:
            if rank == 2:
                summary = replace(summary, user_supplied=True)
            if rank == 1:
                summary = replace(summary, community=True)
                result.setdefault(summary.function, summary)
                # A summary of a member of a type the analyzers only see as a
                # token is kept under the token too (``library_signatures``,
                # "A TYPE NAME ONLY A PULLED FILE GIVES"): the call's node
                # names the token, so the row as written would match nothing.
                for name, token in hidden.items():
                    if summary.function.startswith(name + "."):
                        twin = token + summary.function[len(name):]
                        result.setdefault(twin, replace(summary, function=twin))
            else:
                result[summary.function] = summary
            # Also index by short name (last component)
            if "." in summary.function:
                short = summary.function.rsplit(".", 1)[-1]
                result.setdefault(short, summary)
    return result


_WHAT = "function summary file"

#: WI-hapon: the keys :func:`_read_summary_file` and :func:`_parse_summary`
#: read, at each level. ``provenance`` / ``retrieved`` feed the ADR-0061 tier.
_FILE_KEYS: frozenset[str] = frozenset({"provenance", "retrieved", "summaries"})
_ENTRY_KEYS: frozenset[str] = frozenset({
    "function", "param_to_return", "param_to_self", "mutates_self",
    "side_effect", "sanitizes", "callback",
})
_CALLBACK_KEYS: frozenset[str] = frozenset({
    "param_index", "caller_to_callback_args", "callback_return_to_outer_return",
})
_SANITIZE_KEYS: frozenset[str] = frozenset({"from", "to"})


def _read_summary_file(
    path: Path,
) -> "tuple[dict[str, Any], list[FunctionSummary]]":
    """``(document, parsed summaries)`` for one file, or a refusal naming it.

    Parsed here, per file, rather than after ranking: a broken entry in a
    community file ``include_community=False`` will drop is still a broken
    file, and a refusal that depends on which flag was passed would be a
    refusal a reader cannot reproduce.
    """
    data: dict[str, Any] = read_catalogue_yaml(path, what=_WHAT)
    with unquoted_if_community(path, data, what=_WHAT):
        # WI-hapon: a key nothing reads is refused naming the file -- a
        # ``summary:`` typo read as a file with no summaries.
        reject_unknown_keys(
            data, _FILE_KEYS, origin=f"{_WHAT} {path}", where="top-level",
        )
        entries = data.get("summaries")
        if entries is None:
            return data, []
        if not isinstance(entries, list):
            raise CatalogueError(
                f"{_WHAT} {path}: 'summaries:' must be a list, got "
                f"{type(entries).__name__}."
            )
        parsed: list[FunctionSummary] = []
        for number, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                raise CatalogueError(
                    f"{_WHAT} {path}: summary {number} must be a mapping, got "
                    f"{type(entry).__name__}."
                )
            reject_unknown_keys(
                entry, _ENTRY_KEYS, origin=f"{_WHAT} {path}",
                where=f"summary {number}",
            )
            if isinstance(entry.get("callback"), dict):
                reject_unknown_keys(
                    entry["callback"], _CALLBACK_KEYS, origin=f"{_WHAT} {path}",
                    where=f"summary {number} callback",
                )
            if isinstance(entry.get("sanitizes"), dict):
                for value in entry["sanitizes"].values():
                    if isinstance(value, dict):
                        reject_unknown_keys(
                            value, _SANITIZE_KEYS, origin=f"{_WHAT} {path}",
                            where=f"summary {number} sanitizes",
                        )
            try:
                parsed.append(_parse_summary(entry))
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise CatalogueError(
                    f"{_WHAT} {path}: summary {number} could not be read "
                    f"({type(exc).__name__}: {exc})."
                ) from exc
        return data, parsed


def split_community_summary_files(
    paths: "list[Path]",
) -> "tuple[list[Path], list[Path]]":
    """``(yours, community)``: summary files split by their provenance line.

    The question the verify-claims disclosure asks of the user's
    ``function_summaries.d`` (ADR-0061 ruling 3), answered with this family's
    noun: an unparseable file is refused as a function summary file, not as a
    taint catalogue. A wrong-shape document answers "yours" and the load
    refuses it.
    """
    yours: list[Path] = []
    community: list[Path] = []
    for path in paths:
        data = read_catalogue_yaml(path, what=_WHAT, mapping=False)
        (community if declares_community(data) else yours).append(path)
    return yours, community


def clear_summary_cache() -> None:
    """Clear the summary cache (useful for tests)."""
    _SUMMARY_CACHE.clear()


def _parse_summary(data: dict[str, Any]) -> FunctionSummary:
    """Parse a single function summary from YAML data."""
    sanitizes: list[SanitizeEffect] = []
    for idx_str, san_data in data.get("sanitizes", {}).items():
        sanitizes.append(SanitizeEffect(
            param_index=int(idx_str),
            from_taint=san_data["from"],
            to_taint=san_data["to"],
        ))

    callback = None
    cb_data = data.get("callback")
    if cb_data:
        callback = CallbackFlow(
            param_index=cb_data["param_index"],
            caller_to_callback_args={
                str(k): v for k, v in cb_data.get("caller_to_callback_args", {}).items()
            },
            callback_return_to_outer_return=cb_data.get("callback_return_to_outer_return", False),
        )

    return FunctionSummary(
        function=data["function"],
        param_to_return={int(k): v for k, v in data.get("param_to_return", {}).items()},
        param_to_self={int(k): v for k, v in data.get("param_to_self", {}).items()},
        mutates_self=data.get("mutates_self", False),
        side_effect=data.get("side_effect", False),
        sanitizes=sanitizes,
        callback=callback,
    )


# ---------------------------------------------------------------------------
# Summary inference from DDG (ADR-0017 §4a)
# ---------------------------------------------------------------------------


def infer_summary(
    function_name: str,
    param_names: list[str],
    ddg_edges: list,
    cfg: Any,
) -> FunctionSummary:
    """Infer a FunctionSummary from DDG edges and a FunctionCfg.

    Walks forward through DDG edges from each parameter to determine
    which params flow to the return value. This is the automated
    complement to YAML-declared summaries.

    Algorithm (ADR-0017 §4a):
    1. For each parameter P, find DDG edges where P is defined.
    2. Walk forward through DDG edges: if ``def_var == P`` at some block/line,
       find all uses at other blocks/lines. Continue transitively.
    3. If any use reaches a block containing a return statement,
       record ``param_to_return[P] = True``.
    4. ``return_sources`` is the list of param indices that flow to return.

    Args:
        function_name: The function's qualified name for the summary.
        param_names: Ordered list of parameter variable names.
        ddg_edges: DdgEdge objects from ``solve_reaching_defs()``.
        cfg: A FunctionCfg with populated blocks.

    Returns:
        An inferred FunctionSummary.
    """
    # Find blocks that contain return statements
    return_blocks: set[str] = set()
    for block in cfg.blocks.values():
        for stmt in block.statements:
            if stmt.node_type in ("return_statement", "return_expression"):
                return_blocks.add(block.id)

    # Build DDG forward map: (block, variable) → list of (use_block, use_line, variable)
    ddg_forward: dict[tuple[str, str], list[tuple[str, int, str]]] = {}
    for edge in ddg_edges:
        key = (edge.def_block, edge.variable)
        ddg_forward.setdefault(key, []).append(
            (edge.use_block, edge.use_line, edge.variable)
        )

    param_to_return: dict[int, bool] = {}
    return_sources: list[int] = []

    for idx, param in enumerate(param_names):
        # Walk forward from this parameter through DDG edges
        if _param_reaches_return(param, ddg_edges, ddg_forward, return_blocks):
            param_to_return[idx] = True
            return_sources.append(idx)

    return FunctionSummary(
        function=function_name,
        param_to_return=param_to_return,
    )


def _param_reaches_return(
    param_name: str,
    ddg_edges: list,
    ddg_forward: dict[tuple[str, str], list[tuple[str, int, str]]],
    return_blocks: set[str],
) -> bool:
    """Check if a parameter reaches a return statement via DDG edges.

    BFS through DDG edges starting from all definitions of ``param_name``.
    Follows transitive data flow: if ``x`` flows to a use site where ``y``
    is defined (e.g., ``y = x``), continues tracking ``y``.
    """
    # Build a map from (use_block, use_line) → variables defined at that location
    # This enables transitive flow tracking: x used at line 2 → y defined at line 2
    defs_at_location: dict[tuple[str, int], list[str]] = {}
    for edge in ddg_edges:
        defs_at_location.setdefault((edge.def_block, edge.def_line), []).append(edge.variable)

    # Start BFS from all definitions of the parameter
    visited: set[tuple[str, str]] = set()
    queue: list[tuple[str, str]] = []

    for edge in ddg_edges:
        if edge.variable == param_name:
            key = (edge.def_block, edge.variable)
            if key not in visited:
                visited.add(key)
                queue.append(key)

    while queue:
        current = queue.pop(0)

        # Check all uses reachable from this definition
        for use_block, use_line, _use_var in ddg_forward.get(current, []):
            if use_block in return_blocks:
                return True

            # Find variables defined at the use site (transitive flow)
            for defined_var in defs_at_location.get((use_block, use_line), []):
                next_key = (use_block, defined_var)
                if next_key not in visited:
                    visited.add(next_key)
                    queue.append(next_key)

    return False
